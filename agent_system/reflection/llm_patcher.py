"""Opt-in LLM patcher for SelfReflector: asks a cheap Claude model to fix diagnostics the rule patcher cannot.

Trust model: the AST checks below are a best-effort heuristic that filters obviously unsafe
edits. They are NOT a security boundary. Any candidate they accept is untrusted model output:
SelfReflector marks such a run ``llm_patched`` and ``requires_review`` (CLI stderr warning and
additive JSON keys; MCP payload keys), and the output must be reviewed before use.

What is enforced on every model candidate (see docs/reports/REFACTOR_AUDIT_2026-12-11.md):
- Exact-call allowlist: every Call node in the candidate must also occur in the original, with
  identical AST and no higher multiplicity. Any new or changed call, any duplicated call (a
  module-level reach), or any call whose callee is not a dotted name (e.g. ``x[0]()``) rejects it.
- Dangerous builtins (``__builtins__``, ``__import__``, ``getattr``, ``eval``, ``exec``, ...)
  and dunder attributes may appear only if the original already contains them.
- No new import; no attribute or subscript assignment/deletion rooted in an imported name.
- No rebinding of an imported name, and no new assignment whose value is a dotted reference
  rooted in an import (``run = os.system`` is rejected).
- No new or changed binding (assignment, loop, with, walrus, except) whose name is read by any
  call's arguments (argument flow: ``cmd = [...]`` feeding an unchanged ``subprocess.run(cmd)``).
- No new decorator (``@atexit.register``, ``@functools.cache``, ...).
- Top-level def/class names are a superset of the original's, and the candidate is at least
  50% of the original's length.
- Consequence: fixes that add or change a call, a binding read by a call, or a decorator are
  rejected. The LLM cannot repair syntax errors, because an unparseable original cannot be
  compared and is never patched.

Still not detected (the heuristic is not a sandbox): mutation of an existing object through a
call that already exists (e.g. an unchanged ``lst.append`` on an object whose content changed
elsewhere), and reflection through values that were already present in the original.

Cross-run spend cap: every model call reserves ``max_usd`` in a ledger shared by all runs
(``$AGENT_SYSTEM_DB_DIR/llm_patch_spend.json``, default ``~/.agent_system``) before it starts and
settles to the reported ``total_cost_usd`` afterwards. A call is refused when
``spent + max_usd`` would exceed ``SPEND_CAP_USD``. A missing ledger counts as zero spend. A
corrupt or unreadable ledger, or one that cannot be written, refuses the call (fail closed).

Other safeguards (containment of the child process, not validation of its output):
- The claude child runs in an empty scratch directory. ``--setting-sources project`` still
  loads project settings from the working directory; the empty cwd is what keeps the
  caller's project settings out of reach.
- The child environment is an allowlist (names and prefixes below). Anthropic credentials
  (``ANTHROPIC_*``, ``CLAUDE_*``) are forwarded on purpose so the child can authenticate;
  every other parent variable (other tokens, ``NO_SANDBOX``, ``AGENT_SYSTEM_*``) is withheld.
- The binary must be an absolute path: AGENT_SYSTEM_CLAUDE if set, else ``claude`` on PATH.
"""

from __future__ import annotations

import ast
import contextlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_system.core.contracts import DiagnosticItem

Patcher = Callable[[str, list[DiagnosticItem]], str]
RULE_FIXABLE = {"FORBIDDEN_IMPORT", "FORBIDDEN_CALL", "MISSING_RETURN_TYPE", "BARE_EXCEPT"}  # fixed by SelfReflector rules

# Environment allowlist for the child: exact names plus prefixes. Everything else
# (other tokens, AGENT_SYSTEM_* switches) is withheld. ANTHROPIC_* / CLAUDE_* credentials
# are forwarded on purpose: the child needs them to authenticate (pinned by test_child_env_is_allowlisted).
_ENV_NAMES = frozenset({
    "PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR",
    "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY",
    "https_proxy", "http_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
})
if sys.platform == "win32":  # HOME, USER and TMPDIR under their Windows names, plus what a process needs to start there
    _ENV_NAMES |= {"USERPROFILE", "USERNAME", "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT", "COMSPEC", "PATHEXT"}
_ENV_PREFIXES = ("ANTHROPIC_", "CLAUDE_", "XDG_")
_MIN_LENGTH_RATIO = 0.5
_FORBIDDEN_NAMES = frozenset({
    "__builtins__", "__import__", "globals", "locals", "vars", "getattr", "setattr",
    "delattr", "compile", "eval", "exec", "open",
})
# Cross-run cap on model spend (USD), decided 2026-12-13. Not overridable: no config mechanism exists.
SPEND_CAP_USD = 0.40
_LEDGER_FILE = "llm_patch_spend.json"
_BINDING_NODES = (
    ast.Assign, ast.AugAssign, ast.AnnAssign, ast.For, ast.AsyncFor, ast.With, ast.AsyncWith,
    ast.NamedExpr, ast.comprehension, ast.ExceptHandler,
)


@dataclass
class _Facts:
    calls: Counter[str] = field(default_factory=Counter)  # ast.dump of every Call node, with multiplicity
    non_dotted_calls: int = 0
    names: set[str] = field(default_factory=set)
    dunder_attrs: set[str] = field(default_factory=set)
    imports: set[str] = field(default_factory=set)
    import_bound: set[str] = field(default_factory=set)
    mutated_targets: set[str] = field(default_factory=set)  # ast.dump of Attribute/Subscript targets
    top_level: set[str] = field(default_factory=set)
    decorators: set[str] = field(default_factory=set)  # ast.dump of every decorator expression
    binding_stmts: dict[str, frozenset[str]] = field(default_factory=dict)  # ast.dump of a binding -> names it binds
    alias_stmts: set[str] = field(default_factory=set)  # ast.dump of assignments whose value is rooted in an import
    call_arg_names: set[str] = field(default_factory=set)  # every Name read inside any call's arguments


def _dotted(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def _root_name(node: ast.expr) -> str | None:
    while isinstance(node, (ast.Attribute, ast.Subscript)):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _assign_targets(node: ast.AST) -> list[ast.expr]:
    if isinstance(node, ast.Assign):
        raw = list(node.targets)
    elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
        raw = [node.target]
    elif isinstance(node, ast.Delete):
        raw = list(node.targets)
    else:
        return []
    targets: list[ast.expr] = []
    stack = raw
    while stack:
        item = stack.pop()
        if isinstance(item, (ast.Tuple, ast.List)):
            stack.extend(item.elts)
        else:
            targets.append(item)
    return targets


def _stored_names(node: ast.AST) -> frozenset[str]:
    names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    if isinstance(node, ast.ExceptHandler) and node.name:
        names.add(node.name)
    return frozenset(names)


def _facts(source: str) -> _Facts | None:
    """Collect the capability inventory of a source; None if it cannot be parsed or analysed."""
    try:
        return _facts_of(source)
    except (SyntaxError, ValueError, MemoryError, RecursionError):  # deep trees hit RecursionError in ast.dump
        return None


def _facts_of(source: str) -> _Facts | None:
    """Collect the capability inventory of a source; None if it does not parse."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    facts = _Facts()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                facts.imports.add(alias.name)
                facts.import_bound.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            facts.imports.add(module)
            for alias in node.names:
                facts.imports.add(f"{module}.{alias.name}")
                facts.import_bound.add(alias.asname or alias.name)
        elif isinstance(node, ast.Call):
            facts.calls[ast.dump(node)] += 1
            if _dotted(node.func) is None:
                facts.non_dotted_calls += 1
            for arg in [*node.args, *(kw.value for kw in node.keywords)]:
                facts.call_arg_names.update(n.id for n in ast.walk(arg) if isinstance(n, ast.Name))
        elif isinstance(node, ast.Name):
            facts.names.add(node.id)
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") and node.attr.endswith("__"):
                facts.dunder_attrs.add(node.attr)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            facts.decorators.update(ast.dump(d) for d in node.decorator_list)
        if isinstance(node, _BINDING_NODES):
            facts.binding_stmts[ast.dump(node)] = _stored_names(node)
        for target in _assign_targets(node):
            if isinstance(target, (ast.Attribute, ast.Subscript)):
                facts.mutated_targets.add(ast.dump(target))
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)) and node.value is not None:
            value = _dotted(node.value)
            if value is not None and value.split(".")[0] in facts.import_bound:
                facts.alias_stmts.add(ast.dump(node))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            facts.top_level.add(node.name)
    return facts


def _note(message: str) -> None:
    sys.stderr.write(f"[llm-patcher] {message}\n")


def _accept(original: str, candidate: str) -> bool:
    """True only when the candidate adds no capability and keeps the artifact's structure."""
    before = _facts(original)
    after = _facts(candidate)
    if before is None:
        _note("original does not parse; LLM output cannot be validated, keeping original")
        return False
    if after is None:
        _note("candidate does not parse; keeping original")
        return False
    if after.non_dotted_calls:
        _note("candidate calls a non-dotted callee; keeping original")
        return False
    new_calls = [d for d, n in after.calls.items() if n > before.calls.get(d, 0)]
    if new_calls:
        _note(f"candidate adds, changes, or duplicates {len(new_calls)} call(s); keeping original")
        return False
    new_imports = after.imports - before.imports
    if new_imports:
        _note(f"candidate adds imports {sorted(new_imports)}; keeping original")
        return False
    forbidden = (after.names & _FORBIDDEN_NAMES) - before.names
    if forbidden:
        _note(f"candidate introduces {sorted(forbidden)}; keeping original")
        return False
    new_dunders = after.dunder_attrs - before.dunder_attrs
    if new_dunders:
        _note(f"candidate introduces dunder attributes {sorted(new_dunders)}; keeping original")
        return False
    new_mutations = after.mutated_targets - before.mutated_targets
    if new_mutations:
        # Attribute/subscript writes are only a risk when rooted in an imported name.
        rooted = [t for t in new_mutations if _mutation_root_is_import(candidate, t, after.import_bound)]
        if rooted:
            _note("candidate rebinds attributes of an imported name; keeping original")
            return False
    new_bound: set[str] = set()
    for dump, names in after.binding_stmts.items():
        if dump not in before.binding_stmts:
            new_bound |= names
    rebound = sorted(new_bound & after.import_bound)
    if rebound:
        _note(f"candidate rebinds imported name(s) {rebound}; keeping original")
        return False
    if after.alias_stmts - before.alias_stmts:
        _note("candidate aliases an attribute of an import; keeping original")
        return False
    flowing = sorted(new_bound & after.call_arg_names)
    if flowing:
        _note(f"candidate changes binding(s) {flowing} that feed call arguments; keeping original")
        return False
    if after.decorators - before.decorators:
        _note("candidate adds a decorator; keeping original")
        return False
    dropped = before.top_level - after.top_level
    if dropped:
        _note(f"candidate drops top-level definitions {sorted(dropped)}; keeping original")
        return False
    if len(candidate) < _MIN_LENGTH_RATIO * len(original):
        _note("candidate is drastically shorter than the original; keeping original")
        return False
    return True


def _mutation_root_is_import(source: str, target_dump: str, import_bound: set[str]) -> bool:
    try:
        tree = ast.parse(source)
        for node in ast.walk(tree):
            for target in _assign_targets(node):
                if ast.dump(target) == target_dump:
                    root = _root_name(target)
                    return root is not None and root in import_bound
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return True  # unanalysable: fail closed, treat as rooted in an import
    return False


def _resolve_binary() -> str | None:
    """Absolute path of the claude binary, or None. A relative path is refused."""
    exe = os.environ.get("AGENT_SYSTEM_CLAUDE") or shutil.which("claude")
    if exe is None:
        return None
    if not os.path.isabs(exe):
        _note("claude binary path is not absolute; refusing to run it")
        return None
    return exe


def _child_env() -> dict[str, str]:
    return {
        k: v
        for k, v in os.environ.items()
        if k in _ENV_NAMES or k.startswith(_ENV_PREFIXES)
    }


class SpendLedgerError(RuntimeError):
    """The cross-run spend ledger cannot be read or written; model calls are refused."""


def _ledger_path() -> Path:
    return Path(os.environ.get("AGENT_SYSTEM_DB_DIR") or Path.home() / ".agent_system") / _LEDGER_FILE


if sys.platform == "win32":
    import msvcrt

    def _lock(fd: int) -> None:
        # Lock byte 0 and wait with no timeout, like flock(LOCK_EX); LK_LOCK gives up after ~10 s.
        os.lseek(fd, 0, os.SEEK_SET)
        while True:
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return
            except PermissionError:
                time.sleep(0.05)

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def _ledger_lock(path: Path) -> Iterator[None]:
    """Exclusive advisory lock across processes; the lock file sits next to the ledger."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_fh = open(path.with_name(path.name + ".lock"), "a+", encoding="utf-8")  # noqa: SIM115
    except OSError as exc:
        raise SpendLedgerError(f"cannot open spend ledger lock for {path} ({type(exc).__name__})") from exc
    with lock_fh:
        _lock(lock_fh.fileno())
        try:
            yield
        finally:
            _unlock(lock_fh.fileno())


def _read_spent(path: Path) -> float:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return 0.0
    except (OSError, UnicodeDecodeError) as exc:
        raise SpendLedgerError(f"spend ledger {path} is unreadable ({type(exc).__name__})") from exc
    try:
        spent = json.loads(raw)["spent_usd"]
    except (ValueError, KeyError, TypeError) as exc:
        raise SpendLedgerError(f"spend ledger {path} is corrupt; check actual spend, then fix or remove it") from exc
    if isinstance(spent, bool) or not isinstance(spent, (int, float)) or not math.isfinite(spent) or spent < 0:
        raise SpendLedgerError(f"spend ledger {path} is corrupt (invalid spent_usd)")
    return float(spent)


def _write_spent(path: Path, spent: float) -> None:
    """Atomic replace: readers see either the old or the new ledger, never a partial file."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".llm_patch_spend.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "spent_usd": round(spent, 6)}, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError as exc:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise SpendLedgerError(f"cannot write spend ledger {path} ({type(exc).__name__})") from exc


def _reserve_spend(amount: float) -> bool:
    """Reserve ``amount`` before a model call. False when it would exceed the cross-run cap."""
    path = _ledger_path()
    with _ledger_lock(path):
        spent = _read_spent(path)
        if spent + amount > SPEND_CAP_USD + 1e-9:
            return False
        _write_spent(path, spent + amount)
        return True


def _settle_spend(reserved: float, actual: float) -> None:
    """Replace the reservation with the actual cost of the call that ran."""
    path = _ledger_path()
    try:
        with _ledger_lock(path):
            spent = _read_spent(path)
            _write_spent(path, max(0.0, spent - reserved) + actual)
    except SpendLedgerError as exc:
        _note(f"spend not settled in ledger: {exc}")


def _reported_cost(payload: dict[str, object]) -> float | None:
    cost = payload.get("total_cost_usd")
    if isinstance(cost, bool) or not isinstance(cost, (int, float)) or not math.isfinite(cost) or cost < 0:
        return None
    return float(cost)


def _end_tree(proc: subprocess.Popen[bytes]) -> None:
    """End the child and what it started; a .cmd wrapper alone leaves the program behind it running."""
    if sys.platform == "win32":
        # ponytail: taskkill follows parent ids, so it misses a process whose parent has already exited;
        # a job object (as in observe/_winproc.py) would not.
        taskkill = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run([taskkill, "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=10)
        with contextlib.suppress(OSError):  # it may be ending just now
            proc.kill()
    else:
        with contextlib.suppress(PermissionError, ProcessLookupError):  # macOS: only an exited child is left in it
            os.killpg(proc.pid, signal.SIGKILL)


def _run(argv: list[str], *, input: bytes, timeout: float, **kw: Any) -> subprocess.CompletedProcess[bytes]:
    """``subprocess.run`` with captured output, except that the time limit ends the whole process tree."""
    proc = subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True, **kw
    )
    try:
        stdout, stderr = proc.communicate(input, timeout=timeout)
    except BaseException:  # the new session does not get the terminal's Ctrl+C, so end it here too
        _end_tree(proc)
        # Bounded: a survivor can still hold the pipes. No close then: on Windows it waits for the reader thread.
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.communicate(timeout=5)
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


class ClaudePatcher:
    """One-run LLM patcher: at most one `claude -p` call per instance, and the cross-run cap applies.

    ``produced_candidate`` becomes True once a candidate passed the validator and was
    returned. Callers must treat that output as untrusted code (see the reflector's
    ``llm_patched`` / ``requires_review`` result fields).
    """

    def __init__(self, model: str = "haiku", max_usd: float = 0.20, timeout: int = 120) -> None:
        self.model = model
        self.max_usd = max_usd
        self.timeout = timeout
        self.calls = 0
        self.produced_candidate = False

    def __call__(self, artifact: str, diagnostics: list[DiagnosticItem]) -> str:
        diagnostics = [d for d in diagnostics if d.code not in RULE_FIXABLE]
        if not diagnostics:  # the reflector's rule patcher handles these for free
            return artifact
        if _facts(artifact) is None:  # parse first: an unparseable original is never sent or patched
            _note("original does not parse; keeping original without calling the model")
            return artifact
        if self.calls >= 1:
            return artifact
        self.calls += 1
        exe = _resolve_binary()
        if exe is None:
            _note("no usable claude binary (set AGENT_SYSTEM_CLAUDE or install claude); keeping original")
            return artifact
        try:
            if not _reserve_spend(self.max_usd):
                _note(f"cross-run spend cap ${SPEND_CAP_USD:.2f} would be exceeded; keeping original")
                return artifact
        except SpendLedgerError as exc:
            _note(f"{exc}; refusing model call, keeping original")
            return artifact
        issues = "\n".join(f"- line {d.line}: {d.code} {d.message}" for d in diagnostics)
        prompt = (
            "Fix the violations in this code. Reply with ONLY the complete corrected code, "
            f"no explanation, no markdown fences.\n\nViolations:\n{issues}\n\nCode:\n{artifact}"
        )
        cost = self.max_usd  # a call may spend up to its budget; replaced by the reported cost when present
        try:
            text, reported = self._ask(exe, prompt)
            if reported is not None:
                cost = reported
        finally:
            _settle_spend(self.max_usd, cost)
        if text is None:
            return artifact
        text = text.strip()
        fenced = re.match(r"^```[\w-]*\n(.*?)\n```$", text, re.DOTALL)
        candidate = fenced.group(1) if fenced else text or artifact
        if candidate == artifact or not _accept(artifact, candidate):
            return artifact
        self.produced_candidate = True
        return candidate

    def _ask(self, exe: str, prompt: str) -> tuple[str | None, float | None]:
        """Run the child once. Returns (result text or None, reported cost or None)."""
        # ignore_cleanup_errors: Windows cannot remove the cwd of a process that is still ending
        with tempfile.TemporaryDirectory(prefix="llm-patch-", ignore_cleanup_errors=True) as scratch:
            try:
                proc = _run(
                    [exe, "-p", "--model", self.model, "--output-format", "json", "--no-session-persistence",
                     "--max-budget-usd", str(self.max_usd), "--setting-sources", "project", "--strict-mcp-config",
                     "--disable-slash-commands", "--tools", ""],
                    input=prompt.encode("utf-8", "surrogatepass"), timeout=self.timeout,
                    cwd=scratch, env=_child_env(),
                )
                stdout = proc.stdout.decode("utf-8")  # not text=True: that is the ANSI code page on Windows
            except (OSError, subprocess.TimeoutExpired) as exc:
                _note(f"claude invocation failed: {type(exc).__name__}; keeping original")
                return None, None
            except UnicodeDecodeError:
                _note("claude output is not JSON; keeping original")
                return None, None
        if proc.returncode != 0:
            _note(f"claude exited with status {proc.returncode}; keeping original")
            return None, None
        try:
            payload = json.loads(stdout)
        except (json.JSONDecodeError, RecursionError):  # deeply nested JSON overflows the decoder
            _note("claude output is not JSON; keeping original")
            return None, None
        if not isinstance(payload, dict):
            _note("claude reported an unexpected payload; keeping original")
            return None, None
        cost = _reported_cost(payload)
        if payload.get("is_error") or not isinstance(payload.get("result"), str):
            _note("claude reported an error or unexpected payload; keeping original")
            return None, cost
        return payload["result"], cost


def claude_patcher(model: str = "haiku", max_usd: float = 0.20, timeout: int = 120) -> ClaudePatcher:
    """Return a one-run patcher that calls `claude -p` (no tools, no session, empty scratch cwd)."""
    return ClaudePatcher(model=model, max_usd=max_usd, timeout=timeout)


def default_patcher() -> Patcher | None:
    """LLM patcher only when AGENT_SYSTEM_LLM_PATCH=1 (costs tokens, so never implicit)."""
    return claude_patcher() if os.environ.get("AGENT_SYSTEM_LLM_PATCH") == "1" else None
