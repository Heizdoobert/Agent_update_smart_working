"""Opt-in LLM patcher for SelfReflector: asks a cheap Claude model to fix diagnostics the rule patcher cannot.

Trust model: the AST checks below are a best-effort heuristic that filters obviously unsafe
edits. They are NOT a security boundary. Any candidate they accept is untrusted model output:
SelfReflector marks such a run ``llm_patched`` and ``requires_review`` (CLI stderr warning and
additive JSON keys; MCP payload keys), and the output must be reviewed before use.

What is enforced on every model candidate (see docs/reports/REFACTOR_AUDIT_2026-12-11.md):
- Exact-call allowlist: every Call node in the candidate must also occur, with identical
  AST, in the original. Any new or changed call, or any call whose callee is not a dotted
  name (e.g. ``x[0]()``, ``f()()``), rejects the candidate.
- Dangerous builtins (``__builtins__``, ``__import__``, ``getattr``, ``eval``, ``exec``, ...)
  and dunder attributes may appear only if the original already contains them.
- No new import, and no attribute or subscript assignment/deletion rooted in an imported name
  (which would rebind a module function such as ``os.system``).
- Top-level def/class names are a superset of the original's, and the candidate is at least
  50% of the original's length.
- Consequence: fixes that add or change a call are rejected. The LLM cannot repair syntax
  errors, because an unparseable original cannot be compared and is never patched.

Known gaps (accepted by the heuristic; pinned by ``test_known_gap_*`` in tests/test_llm_patcher.py):
- Name rebinding of an imported callable (``run = os.system``) is not detected.
- Argument flow: a new assignment can change the values passed into an unchanged call.
- Import-time reach: a new module-level call that duplicates an existing call is accepted.
- Decorators (e.g. ``@atexit.register``) are not inspected.

Other safeguards (containment of the child process, not validation of its output):
- The claude child runs in an empty scratch directory. ``--setting-sources project`` still
  loads project settings from the working directory; the empty cwd is what keeps the
  caller's project settings out of reach.
- The child environment is an allowlist (names and prefixes below); API keys and other
  secrets in the parent environment are not forwarded.
- The binary must be an absolute path: AGENT_SYSTEM_CLAUDE if set, else ``claude`` on PATH.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field

from agent_system.core.contracts import DiagnosticItem

Patcher = Callable[[str, list[DiagnosticItem]], str]
RULE_FIXABLE = {"FORBIDDEN_IMPORT", "FORBIDDEN_CALL", "MISSING_RETURN_TYPE", "BARE_EXCEPT"}  # fixed by SelfReflector rules

# Environment allowlist for the child: exact names plus prefixes. Everything else
# (API keys, tokens, AGENT_SYSTEM_* switches) is withheld from the model process.
_ENV_NAMES = frozenset({
    "PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR",
    "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "ALL_PROXY",
    "https_proxy", "http_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
})
_ENV_PREFIXES = ("ANTHROPIC_", "CLAUDE_", "XDG_")
_MIN_LENGTH_RATIO = 0.5
_FORBIDDEN_NAMES = frozenset({
    "__builtins__", "__import__", "globals", "locals", "vars", "getattr", "setattr",
    "delattr", "compile", "eval", "exec", "open",
})


@dataclass
class _Facts:
    calls: set[str] = field(default_factory=set)  # ast.dump of every Call node
    non_dotted_calls: int = 0
    names: set[str] = field(default_factory=set)
    dunder_attrs: set[str] = field(default_factory=set)
    imports: set[str] = field(default_factory=set)
    import_bound: set[str] = field(default_factory=set)
    mutated_targets: set[str] = field(default_factory=set)  # ast.dump of Attribute/Subscript targets
    top_level: set[str] = field(default_factory=set)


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


def _facts(source: str) -> _Facts | None:
    """Collect the capability inventory of a source; None if it cannot be parsed or analysed."""
    try:
        tree = ast.parse(source)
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
                facts.calls.add(ast.dump(node))
                if _dotted(node.func) is None:
                    facts.non_dotted_calls += 1
            elif isinstance(node, ast.Name):
                facts.names.add(node.id)
            elif isinstance(node, ast.Attribute):
                if node.attr.startswith("__") and node.attr.endswith("__"):
                    facts.dunder_attrs.add(node.attr)
            for target in _assign_targets(node):
                if isinstance(target, (ast.Attribute, ast.Subscript)):
                    facts.mutated_targets.add(ast.dump(target))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                facts.top_level.add(node.name)
        return facts
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return None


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
    new_calls = after.calls - before.calls
    if new_calls:
        _note(f"candidate adds or changes {len(new_calls)} call(s); keeping original")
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


class ClaudePatcher:
    """One-run LLM patcher: at most one `claude -p` call per instance.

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
        issues = "\n".join(f"- line {d.line}: {d.code} {d.message}" for d in diagnostics)
        prompt = (
            "Fix the violations in this code. Reply with ONLY the complete corrected code, "
            f"no explanation, no markdown fences.\n\nViolations:\n{issues}\n\nCode:\n{artifact}"
        )
        with tempfile.TemporaryDirectory(prefix="llm-patch-") as scratch:
            try:
                proc = subprocess.run(
                    [exe, "-p", "--model", self.model, "--output-format", "json", "--no-session-persistence",
                     "--max-budget-usd", str(self.max_usd), "--setting-sources", "project", "--strict-mcp-config",
                     "--disable-slash-commands", "--tools", ""],
                    input=prompt.encode("utf-8"), capture_output=True, timeout=self.timeout,
                    cwd=scratch, env=_child_env(),
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                _note(f"claude invocation failed: {type(exc).__name__}; keeping original")
                return artifact
        if proc.returncode != 0:
            _note(f"claude exited with status {proc.returncode}; keeping original")
            return artifact
        try:
            payload = json.loads(proc.stdout)
        except (json.JSONDecodeError, RecursionError, UnicodeDecodeError):
            _note("claude output is not JSON; keeping original")
            return artifact
        if not isinstance(payload, dict) or payload.get("is_error") or not isinstance(payload.get("result"), str):
            _note("claude reported an error or unexpected payload; keeping original")
            return artifact
        text = payload["result"].strip()
        fenced = re.match(r"^```[\w-]*\n(.*?)\n```$", text, re.DOTALL)
        candidate = fenced.group(1) if fenced else text or artifact
        if candidate == artifact or not _accept(artifact, candidate):
            return artifact
        self.produced_candidate = True
        return candidate


def claude_patcher(model: str = "haiku", max_usd: float = 0.20, timeout: int = 120) -> ClaudePatcher:
    """Return a one-run patcher that calls `claude -p` (no tools, no session, empty scratch cwd)."""
    return ClaudePatcher(model=model, max_usd=max_usd, timeout=timeout)


def default_patcher() -> Patcher | None:
    """LLM patcher only when AGENT_SYSTEM_LLM_PATCH=1 (costs tokens, so never implicit)."""
    return claude_patcher() if os.environ.get("AGENT_SYSTEM_LLM_PATCH") == "1" else None
