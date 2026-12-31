"""Gate 2 cli/main round-2 mutation killers (agent_system/cli/main.py only).

Three layers:
1. Parser contract: build_parser().parse_args() namespaces, defaults, types,
   choices, required flags, exit codes.
2. Branch outcomes: main(argv) in-process per subcommand, with all state under
   tmp_path (AGENT_SYSTEM_DB_DIR, HOME, cwd). No subprocesses, no embeddings.
3. Help snapshot: rendered `--help` for every (sub)command with COLUMNS pinned
   to 80. argparse help/description strings are the CLI's user-facing contract;
   this table is the cheap, deterministic way to pin them. Any help edit must
   update the table on purpose.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from agent_system import __version__, doctor
from agent_system.cli import main as cli
from agent_system.cli.main import _read_input, build_parser, main
from agent_system.sdk.installer import UNIVERSAL_SYSTEM_INSTRUCTION

_HELP: dict[str, str] = {
    "<root>": """\
usage: agent-system [-h] [--version]
                    {doctor,install,init,scan,mcp,plan,critic,reflect,memory,skill,session,metrics} ...

Cognitive Agent Framework CLI: Reasoning, Reflection, Memory & Skills

positional arguments:
  {doctor,install,init,scan,mcp,plan,critic,reflect,memory,skill,session,metrics}
    doctor              Health report: memory DB, embeddings, MCP clients,
                        flow-task bridge
    install             Install System Instructions and MCP server into AI
                        clients (Claude Desktop, Cursor, etc.)
    init                Bootstrap project SDK configuration interactively or
                        via auto-scan
    scan                Scan codebase and extract manifest/rules
    mcp                 Run Model Context Protocol (MCP) JSON-RPC 2.0 stdio
                        server
    plan                Synthesize action plan via A* or MCTS
    critic              Audit artifact compliance with static rules
    reflect             In-memory self-reflection and auto-patching
    memory              Semantic and Episodic memory management
    skill               Dynamic skill discovery and injection
    session             Session token management across commands
    metrics             KPI dashboard (context, KV-cache, rollback,
                        verification, retry ceiling)

options:
  -h, --help            show this help message and exit
  --version             show program's version number and exit
""",
    "doctor": """\
usage: agent-system doctor [-h] [--json]

options:
  -h, --help  show this help message and exit
  --json      Output machine-readable JSON
""",
    "install": """\
usage: agent-system install [-h]
                            [--target {all,agy,antigravity,claude,cursor,windsurf,hermes,opencode,mcp,rules,hooks}]
                            [--dry-run] [--print-instruction] [--json]

options:
  -h, --help            show this help message and exit
  --target {all,agy,antigravity,claude,cursor,windsurf,hermes,opencode,mcp,rules,hooks}
                        Target client or component (default: all; hooks =
                        Claude Code hooks, never part of all)
  --dry-run             Preview changes without modifying config files
  --print-instruction   Print the Universal System Instruction markdown to
                        stdout
  --json                Output installation summary as JSON
""",
    "init": """\
usage: agent-system init [-h] [--target-dir TARGET_DIR] [--root ROOT] [--auto]
                         [--json] [--force] [--memory-only]

options:
  -h, --help            show this help message and exit
  --target-dir TARGET_DIR
                        Target project directory
  --root ROOT           Target project root directory
  --auto                Auto-scan and initialize brownfield project without
                        prompts
  --json                Output initialization result as JSON
  --force               Re-index every doc, bypass incremental fingerprint
                        skip
  --memory-only         Only write Tier-2 memory (SQLite); do NOT create
                        AGENTS.md / agent_plugin.json in the target repo
""",
    "scan": """\
usage: agent-system scan [-h] [--root ROOT] [--json]

options:
  -h, --help   show this help message and exit
  --root ROOT  Root directory to scan
  --json       Output machine-readable JSON
""",
    "mcp": """\
usage: agent-system mcp [-h] [--root ROOT]

options:
  -h, --help   show this help message and exit
  --root ROOT  Root directory for tools context
""",
    "plan": """\
usage: agent-system plan [-h] [--initial INITIAL] [--actions ACTIONS]
                         --goal-key GOAL_KEY [--goal-value GOAL_VALUE]
                         [--method {astar,mcts}] [--simulations SIMULATIONS]
                         [--max-depth MAX_DEPTH] [--no-memory-priors]

options:
  -h, --help            show this help message and exit
  --initial INITIAL     Path to initial state JSON or '-' for stdin
  --actions ACTIONS     Path to actions JSON (optional if provided by plugin)
  --goal-key GOAL_KEY   State attribute key denoting goal
  --goal-value GOAL_VALUE
                        State attribute value denoting goal
  --method {astar,mcts}
                        Planning method
  --simulations SIMULATIONS
                        MCTS rollout simulations
  --max-depth MAX_DEPTH
                        Max rollout depth
  --no-memory-priors    Disable Semantic/Episodic memory experience priors (on
                        by default)
""",
    "critic": """\
usage: agent-system critic [-h] [--file FILE]
                           [--language {auto,python,json,markdown,manifest,text}]
                           [--strict]

options:
  -h, --help            show this help message and exit
  --file FILE           Path to artifact file or '-' for stdin
  --language {auto,python,json,markdown,manifest,text}
                        Target language/format to evaluate (default: auto)
  --strict              Require type annotations
""",
    "reflect": """\
usage: agent-system reflect [-h] [--file FILE]
                            [--max-iterations MAX_ITERATIONS] [--strict]
                            [--output-code] [--task-id TASK_ID]
                            [--issue-key ISSUE_KEY]

options:
  -h, --help            show this help message and exit
  --file FILE           Path to artifact file or '-' for stdin
  --max-iterations MAX_ITERATIONS
                        Max repair iterations (<=5)
  --strict              Require type annotations
  --output-code         Output raw repaired code only
  --task-id TASK_ID     Optional task ID linked to the persisted reflection
                        insight
  --issue-key ISSUE_KEY
                        Optional issue key for the auto-recovery recipe in
                        episodic memory
""",
    "memory": """\
usage: agent-system memory [-h]
                           {index,search,recipe-record,recipe-get,rebuild-graph,map,inbox-add,inbox-import,review} ...

positional arguments:
  {index,search,recipe-record,recipe-get,rebuild-graph,map,inbox-add,inbox-import,review}
    index               Index document into semantic search
    search              BM25 search over semantic memory
    recipe-record       Record recovery recipe
    recipe-get          Lookup recovery recipe
    rebuild-graph       Rebuild similarity edges from stored embeddings
                        (offline)
    map                 Write short folder notes of a git project (one Haiku
                        call when it changed)
    inbox-add           Screen one memory proposal and add it to the inbox
    inbox-import        Import JSONL proposals into the inbox
    review              List, show or approve inbox proposals (approving needs
                        a human terminal)

options:
  -h, --help            show this help message and exit
""",
    "memory index": """\
usage: agent-system memory index [-h] --id ID --content CONTENT
                                 [--category CATEGORY] [--root ROOT]

options:
  -h, --help           show this help message and exit
  --id ID              Document ID
  --content CONTENT    Document text
  --category CATEGORY  Category tag
  --root ROOT          Checkout the document belongs to (default: cwd; its git
                       root is stored)
""",
    "memory search": """\
usage: agent-system memory search [-h] --query QUERY [--category CATEGORY]
                                  [--top-k TOP_K] [--expand-parents] [--deep]
                                  [--root ROOT] [--all]

options:
  -h, --help           show this help message and exit
  --query QUERY        Search query
  --category CATEGORY  Filter category
  --top-k TOP_K        Max results
  --expand-parents     Expand top-3 with parent trace/recipe context
  --deep               Also return graph neighbours of the top 3 (slower)
  --root ROOT          Search this checkout (default: cwd)
  --all                Search every checkout. Outside a git repo nothing is
                       filtered (all checkouts are searched).
""",
    "memory recipe-record": """\
usage: agent-system memory recipe-record [-h] --key KEY --recipe RECIPE
                                         [--root ROOT]

options:
  -h, --help       show this help message and exit
  --key KEY        Error or issue key
  --recipe RECIPE  Recovery recipe description
  --root ROOT      Checkout the recipe belongs to (default: cwd; its git root
                   is stored)
""",
    "memory recipe-get": """\
usage: agent-system memory recipe-get [-h] --key KEY [--root ROOT]

options:
  -h, --help   show this help message and exit
  --key KEY    Error or issue key
  --root ROOT  Checkout to read (default: cwd)
""",
    "skill": """\
usage: agent-system skill [-h] {list,get,inject} ...

positional arguments:
  {list,get,inject}
    list             List registered skills
    get              Get skill details
    inject           Build bounded skill prompt context

options:
  -h, --help         show this help message and exit
""",
    "skill list": """\
usage: agent-system skill list [-h] [--root-dir ROOT_DIR]

options:
  -h, --help           show this help message and exit
  --root-dir ROOT_DIR  Root directory to scan
""",
    "skill get": """\
usage: agent-system skill get [-h] --name NAME [--root-dir ROOT_DIR]

options:
  -h, --help           show this help message and exit
  --name NAME          Skill name
  --root-dir ROOT_DIR  Root directory
""",
    "skill inject": """\
usage: agent-system skill inject [-h] --names NAMES [--max-bytes MAX_BYTES]
                                 [--root-dir ROOT_DIR]

options:
  -h, --help            show this help message and exit
  --names NAMES         Comma-separated skill names
  --max-bytes MAX_BYTES
                        Max bytes budget (<3KB)
  --root-dir ROOT_DIR   Root directory
""",
    "session": """\
usage: agent-system session [-h] {list,get,set,delete} ...

positional arguments:
  {list,get,set,delete}
    list                List all active sessions
    get                 Get session data
    set                 Set session key-value
    delete              Delete session

options:
  -h, --help            show this help message and exit
""",
    "session list": """\
usage: agent-system session list [-h]

options:
  -h, --help  show this help message and exit
""",
    "session get": """\
usage: agent-system session get [-h] --id ID

options:
  -h, --help  show this help message and exit
  --id ID     Session ID
""",
    "session set": """\
usage: agent-system session set [-h] --id ID --key KEY --value VALUE

options:
  -h, --help     show this help message and exit
  --id ID        Session ID
  --key KEY      Key
  --value VALUE  Value
""",
    "session delete": """\
usage: agent-system session delete [-h] --id ID

options:
  -h, --help  show this help message and exit
  --id ID     Session ID
""",
    "metrics": """\
usage: agent-system metrics [-h] [--json] [--by-tool]
                            [--context-pct CONTEXT_PCT]

options:
  -h, --help            show this help message and exit
  --json                Machine-readable JSON output
  --by-tool             Per-tool MCP telemetry breakdown (v0.5)
  --context-pct CONTEXT_PCT
                        Override context usage % (default: read from claude-
                        progress.txt)
""",
}


PLAN_INIT = {"has_key": False, "door_unlocked": False}
PLAN_ACTIONS = [
    {"name": "pickup_key", "cost": 1.0, "preconditions": {"has_key": False}, "effects": {"has_key": True}},
    {"name": "unlock_door", "cost": 1.0, "preconditions": {"has_key": True, "door_unlocked": False}, "effects": {"door_unlocked": True}},
]


class _Tty(io.StringIO):
    def isatty(self) -> bool:  # noqa: D401 - stdin double
        return True


@pytest.fixture(autouse=True)
def _cli_env(tmp_path, monkeypatch):
    db = tmp_path / "db"
    db.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(db))
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.delenv("AGENT_SYSTEM_LLM_PATCH", raising=False)
    monkeypatch.delenv("FLOW_TASK_BIN", raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _run(argv, capsys):
    rc = main(argv)
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def _parse(argv):
    ns = build_parser().parse_args(argv)
    fields = {k: v for k, v in vars(ns).items() if k != "func"}
    return fields, ns.func


# ── 1. Parser contract ─────────────────────────────────────────────────────

DEFAULT_CASES = [
    (["doctor"], {"command": "doctor", "json": False}, cli.cmd_doctor),
    (
        ["install"],
        {"command": "install", "target": "all", "dry_run": False, "print_instruction": False, "json": False},
        cli.cmd_install,
    ),
    (
        ["init"],
        {"command": "init", "target_dir": None, "root": None, "auto": False, "json": False, "force": False, "memory_only": False},
        cli.cmd_init,
    ),
    (["scan"], {"command": "scan", "root": ".", "json": False}, cli.cmd_scan),
    (["mcp"], {"command": "mcp", "root": "."}, cli.cmd_mcp),
    (
        ["plan", "--goal-key", "g"],
        {
            "command": "plan",
            "initial": None,
            "actions": None,
            "goal_key": "g",
            "goal_value": None,
            "method": "astar",
            "simulations": 50,
            "max_depth": 15,
            "no_memory_priors": False,
        },
        cli.cmd_plan,
    ),
    (["critic"], {"command": "critic", "file": "-", "language": "auto", "strict": False}, cli.cmd_critic),
    (
        ["reflect"],
        {"command": "reflect", "file": "-", "max_iterations": 3, "strict": False, "output_code": False, "task_id": None, "issue_key": None},
        cli.cmd_reflect,
    ),
    (
        ["memory", "index", "--id", "i", "--content", "c"],
        {"command": "memory", "memory_action": "index", "id": "i", "content": "c", "category": "general", "root": "."},
        cli.cmd_memory,
    ),
    (
        ["memory", "search", "--query", "q"],
        {"command": "memory", "memory_action": "search", "query": "q", "category": None, "top_k": 3, "expand_parents": False, "deep": False, "root": ".", "all": False},
        cli.cmd_memory,
    ),
    (
        ["memory", "recipe-record", "--key", "k", "--recipe", "r"],
        {"command": "memory", "memory_action": "recipe-record", "key": "k", "recipe": "r", "root": "."},
        cli.cmd_memory,
    ),
    (["memory", "recipe-get", "--key", "k"], {"command": "memory", "memory_action": "recipe-get", "key": "k", "root": "."}, cli.cmd_memory),
    (["skill", "list"], {"command": "skill", "skill_action": "list", "root_dir": None}, cli.cmd_skill),
    (["skill", "get", "--name", "n"], {"command": "skill", "skill_action": "get", "name": "n", "root_dir": None}, cli.cmd_skill),
    (
        ["skill", "inject", "--names", "a,b"],
        {"command": "skill", "skill_action": "inject", "names": "a,b", "max_bytes": 3072, "root_dir": None},
        cli.cmd_skill,
    ),
    (["session", "list"], {"command": "session", "session_action": "list"}, cli.cmd_session),
    (["session", "get", "--id", "i"], {"command": "session", "session_action": "get", "id": "i"}, cli.cmd_session),
    (
        ["session", "set", "--id", "i", "--key", "k", "--value", "v"],
        {"command": "session", "session_action": "set", "id": "i", "key": "k", "value": "v"},
        cli.cmd_session,
    ),
    (["session", "delete", "--id", "i"], {"command": "session", "session_action": "delete", "id": "i"}, cli.cmd_session),
    (["metrics"], {"command": "metrics", "json": False, "by_tool": False, "context_pct": None, "tool_surface": 12}, cli.cmd_metrics),
]


@pytest.mark.parametrize(("argv", "expected", "func"), DEFAULT_CASES, ids=lambda x: " ".join(x) if isinstance(x, list) else "")
def test_parser_defaults_per_subcommand(argv, expected, func):
    fields, handler = _parse(argv)
    assert fields == expected
    assert handler is func


NONDEFAULT_CASES = [
    (["doctor", "--json"], {"command": "doctor", "json": True}),
    (
        ["install", "--target", "cursor", "--dry-run", "--print-instruction", "--json"],
        {"command": "install", "target": "cursor", "dry_run": True, "print_instruction": True, "json": True},
    ),
    (
        ["init", "--target-dir", "td", "--root", "r", "--auto", "--json", "--force", "--memory-only"],
        {"command": "init", "target_dir": "td", "root": "r", "auto": True, "json": True, "force": True, "memory_only": True},
    ),
    (["scan", "--root", "/x", "--json"], {"command": "scan", "root": "/x", "json": True}),
    (["mcp", "--root", "/y"], {"command": "mcp", "root": "/y"}),
    (
        [
            "plan",
            "--initial",
            "{}",
            "--actions",
            "[]",
            "--goal-key",
            "g",
            "--goal-value",
            "5",
            "--method",
            "mcts",
            "--simulations",
            "7",
            "--max-depth",
            "4",
            "--no-memory-priors",
        ],
        {
            "command": "plan",
            "initial": "{}",
            "actions": "[]",
            "goal_key": "g",
            "goal_value": "5",
            "method": "mcts",
            "simulations": 7,
            "max_depth": 4,
            "no_memory_priors": True,
        },
    ),
    (
        ["critic", "--file", "f.py", "--language", "markdown", "--strict"],
        {"command": "critic", "file": "f.py", "language": "markdown", "strict": True},
    ),
    (
        ["reflect", "--file", "f", "--max-iterations", "2", "--strict", "--output-code", "--task-id", "t", "--issue-key", "ik"],
        {
            "command": "reflect",
            "file": "f",
            "max_iterations": 2,
            "strict": True,
            "output_code": True,
            "task_id": "t",
            "issue_key": "ik",
        },
    ),
    (
        ["memory", "index", "--id", "i", "--content", "c", "--category", "cat"],
        {"command": "memory", "memory_action": "index", "id": "i", "content": "c", "category": "cat", "root": "."},
    ),
    (
        ["memory", "search", "--query", "q", "--category", "c", "--top-k", "9", "--expand-parents"],
        {"command": "memory", "memory_action": "search", "query": "q", "category": "c", "top_k": 9, "expand_parents": True, "deep": False, "root": ".", "all": False},
    ),
    (
        ["skill", "inject", "--names", "a", "--max-bytes", "100", "--root-dir", "rd"],
        {"command": "skill", "skill_action": "inject", "names": "a", "max_bytes": 100, "root_dir": "rd"},
    ),
    (["skill", "get", "--name", "n", "--root-dir", "rd"], {"command": "skill", "skill_action": "get", "name": "n", "root_dir": "rd"}),
    (["skill", "list", "--root-dir", "rd"], {"command": "skill", "skill_action": "list", "root_dir": "rd"}),
    (
        ["metrics", "--json", "--by-tool", "--context-pct", "33"],
        {"command": "metrics", "json": True, "by_tool": True, "context_pct": 33, "tool_surface": 12},
    ),
]


@pytest.mark.parametrize(("argv", "expected"), NONDEFAULT_CASES, ids=lambda x: " ".join(x) if isinstance(x, list) else "")
def test_parser_explicit_values_and_types(argv, expected):
    fields, _ = _parse(argv)
    assert fields == expected
    for key, value in expected.items():
        assert type(fields[key]) is type(value)


@pytest.mark.parametrize("target", ["all", "agy", "antigravity", "claude", "cursor", "windsurf", "hermes", "opencode", "mcp", "rules", "hooks"])
def test_install_target_choices_accepted(target):
    fields, _ = _parse(["install", "--target", target])
    assert fields["target"] == target


@pytest.mark.parametrize(
    "argv",
    [
        ["install", "--target", "vscode"],
        ["critic", "--language", "cobol"],
        ["plan", "--goal-key", "g", "--method", "dfs"],
    ],
)
def test_invalid_choice_exits_2(argv, capsys):
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(argv)
    assert exc.value.code == 2


@pytest.mark.parametrize("language", ["auto", "python", "json", "markdown", "manifest", "text"])
def test_critic_language_choices_accepted(language):
    fields, _ = _parse(["critic", "--language", language])
    assert fields["language"] == language


@pytest.mark.parametrize(
    "argv",
    [
        ["plan"],
        ["plan", "--initial", "{}"],
        ["memory", "index", "--content", "c"],
        ["memory", "index", "--id", "i"],
        ["memory", "search"],
        ["memory", "recipe-record", "--key", "k"],
        ["memory", "recipe-record", "--recipe", "r"],
        ["memory", "recipe-get"],
        ["skill", "get"],
        ["skill", "inject"],
        ["session", "get"],
        ["session", "set", "--id", "i", "--key", "k"],
        ["session", "set", "--id", "i", "--value", "v"],
        ["session", "delete"],
        ["memory"],
        ["skill"],
        ["session"],
        [],
        ["bogus"],
    ],
)
def test_missing_required_or_unknown_command_exits_2(argv):
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(argv)
    assert exc.value.code == 2


@pytest.mark.parametrize(
    "argv",
    [
        ["plan", "--goal-key", "g", "--simulations", "x"],
        ["plan", "--goal-key", "g", "--max-depth", "x"],
        ["memory", "search", "--query", "q", "--top-k", "x"],
        ["skill", "inject", "--names", "a", "--max-bytes", "x"],
        ["metrics", "--context-pct", "x"],
        ["reflect", "--max-iterations", "x"],
    ],
)
def test_non_integer_numeric_flags_exit_2(argv):
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(argv)
    assert exc.value.code == 2


def test_version_flag_prints_package_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out == f"agent-system {__version__}\n"


# ── 2. _read_input branches ────────────────────────────────────────────────


def test_read_input_inline_json_returned_verbatim(monkeypatch):
    raw = '  {"a": 1}  '
    assert _read_input(raw) == raw
    assert _read_input("[1, 2]") == "[1, 2]"


def test_read_input_none_reads_piped_stdin(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("piped"))
    assert _read_input(None) == "piped"


def test_read_input_none_on_tty_returns_empty(monkeypatch):
    monkeypatch.setattr(sys, "stdin", _Tty("ignored"))
    assert _read_input(None) == ""
    assert _read_input("") == ""


def test_read_input_dash_reads_stdin_even_on_tty(monkeypatch):
    monkeypatch.setattr(sys, "stdin", _Tty("from-dash"))
    assert _read_input("-") == "from-dash"


def test_read_input_reads_file(tmp_path):
    p = tmp_path / "in.txt"
    p.write_text("file body", encoding="utf-8")
    assert _read_input(str(p)) == "file body"


def test_read_input_missing_file_exits_1(capsys):
    with pytest.raises(SystemExit) as exc:
        _read_input("definitely-missing.json")
    assert exc.value.code == 1
    assert capsys.readouterr().err == "Error: File 'definitely-missing.json' not found.\n"


def test_read_input_directory_is_not_a_file(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        _read_input(str(tmp_path))
    assert exc.value.code == 1


# ── 3. Subcommand branch outcomes ──────────────────────────────────────────


def test_main_no_args_non_interactive_prints_root_help(monkeypatch, capsys):
    monkeypatch.setattr(shutil, "get_terminal_size", lambda fallback=(80, 24): os.terminal_size((80, 24)))
    rc, out, _ = _run([], capsys)
    assert rc == 0
    assert out.replace("optional arguments:", "options:").replace("\r\n", "\n") == _HELP["<root>"]


def test_plan_inline_inputs_emit_exact_shape(capsys):
    rc, out, err = _run(
        ["plan", "--initial", json.dumps(PLAN_INIT), "--actions", json.dumps(PLAN_ACTIONS), "--goal-key", "door_unlocked"],
        capsys,
    )
    assert rc == 0, err
    res = json.loads(out)
    assert set(res) == {"plan_id", "goal_id", "score", "rationale", "steps"}
    assert [s["action"] for s in res["steps"]] == ["pickup_key", "unlock_door"]
    assert [s["step"] for s in res["steps"]] == sorted(s["step"] for s in res["steps"])
    assert set(res["steps"][0]) == {"step", "action", "params"}
    assert res["score"] == 98.0  # 2 steps at cost 1.0 -> score 98.0
    assert res["rationale"]


def test_plan_reads_initial_and_actions_from_stdin_dash(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(PLAN_ACTIONS)))
    rc, out, err = _run(
        ["plan", "--initial", json.dumps(PLAN_INIT), "--actions", "-", "--goal-key", "door_unlocked"],
        capsys,
    )
    assert rc == 0, err
    assert len(json.loads(out)["steps"]) == 2


def test_plan_initial_from_piped_stdin_when_flag_omitted(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(PLAN_INIT)))
    rc, out, err = _run(["plan", "--actions", json.dumps(PLAN_ACTIONS), "--goal-key", "door_unlocked"], capsys)
    assert rc == 0, err
    assert len(json.loads(out)["steps"]) == 2


def test_plan_missing_initial_reports_error(capsys):
    rc, out, err = _run(["plan", "--actions", json.dumps(PLAN_ACTIONS), "--goal-key", "door_unlocked"], capsys)
    assert rc == 1
    assert out == ""
    assert err == "Error: Missing initial state JSON (--initial or stdin).\n"


def test_plan_empty_actions_stdin_reports_error(capsys):
    rc, out, err = _run(["plan", "--initial", json.dumps(PLAN_INIT), "--actions", "-", "--goal-key", "door_unlocked"], capsys)
    assert rc == 1
    assert err == "Error: Missing actions JSON (--actions).\n"


def test_plan_missing_actions_file_exits_1(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["plan", "--initial", json.dumps(PLAN_INIT), "--actions", "nope.json", "--goal-key", "door_unlocked"])
    assert exc.value.code == 1
    assert "File 'nope.json' not found." in capsys.readouterr().err


def test_plan_without_actions_or_plugin_reports_no_actions(capsys):
    rc, out, err = _run(["plan", "--initial", json.dumps(PLAN_INIT), "--goal-key", "door_unlocked"], capsys)
    assert rc == 1
    assert err == "Error: No action definitions found via --actions or project plugin.\n"


def test_plan_plugin_load_failure_warns_then_reports_no_actions(monkeypatch, capsys):
    class _Boom:
        def __init__(self, **_kwargs):
            raise RuntimeError("boom")

    monkeypatch.setattr("agent_system.cli.commands.reasoning.PluginRegistry", _Boom)
    rc, out, err = _run(["plan", "--initial", json.dumps(PLAN_INIT), "--goal-key", "door_unlocked"], capsys)
    assert rc == 1
    assert err == ("Warning: Failed to load plugin actions: boom\nError: No action definitions found via --actions or project plugin.\n")


def test_plan_unreachable_goal_reports_failure(capsys):
    rc, out, err = _run(
        ["plan", "--initial", json.dumps(PLAN_INIT), "--actions", json.dumps(PLAN_ACTIONS), "--goal-key", "never_set"],
        capsys,
    )
    assert rc == 1
    assert out == ""
    assert err == "Planning failed: No valid path found to goal.\n"


def test_plan_goal_value_json_true_matches_boolean(capsys):
    rc, out, err = _run(
        [
            "plan",
            "--initial",
            json.dumps(PLAN_INIT),
            "--actions",
            json.dumps(PLAN_ACTIONS),
            "--goal-key",
            "door_unlocked",
            "--goal-value",
            "true",
        ],
        capsys,
    )
    assert rc == 0, err


def test_plan_goal_value_non_json_is_compared_as_string(capsys):
    # "yes" is not JSON, so the goal is the string "yes"; the state holds True, never equal.
    rc, out, err = _run(
        [
            "plan",
            "--initial",
            json.dumps(PLAN_INIT),
            "--actions",
            json.dumps(PLAN_ACTIONS),
            "--goal-key",
            "door_unlocked",
            "--goal-value",
            "yes",
        ],
        capsys,
    )
    assert rc == 1
    assert err == "Planning failed: No valid path found to goal.\n"


def test_plan_action_cost_field_drives_score(capsys):
    acts = [dict(a, cost=5.0) for a in PLAN_ACTIONS]
    rc, out, err = _run(
        ["plan", "--initial", json.dumps(PLAN_INIT), "--actions", json.dumps(acts), "--goal-key", "door_unlocked"],
        capsys,
    )
    assert rc == 0, err
    assert json.loads(out)["score"] == 90.0


def test_plan_action_defaults_cost_preconditions_effects(capsys):
    # No cost/preconditions/effects keys: defaults must make the action applicable and effective.
    rc, out, err = _run(
        [
            "plan",
            "--initial",
            json.dumps({"done": False}),
            "--actions",
            json.dumps([{"name": "finish", "effects": {"done": True}}]),
            "--goal-key",
            "done",
        ],
        capsys,
    )
    assert rc == 0, err
    res = json.loads(out)
    assert [s["action"] for s in res["steps"]] == ["finish"]


def test_plan_mcts_reaches_goal(capsys):
    rc, out, err = _run(
        [
            "plan",
            "--initial",
            json.dumps(PLAN_INIT),
            "--actions",
            json.dumps(PLAN_ACTIONS),
            "--goal-key",
            "door_unlocked",
            "--method",
            "mcts",
            "--simulations",
            "300",
        ],
        capsys,
    )
    assert rc == 0, err
    assert [s["action"] for s in json.loads(out)["steps"]] == ["pickup_key", "unlock_door"]


def test_plan_memory_recipe_surfaces_warning(capsys):
    from agent_system.memory.episodic import EpisodicMemory

    EpisodicMemory().record_recipe("unlock_door", "Check the key slot first")
    rc, out, err = _run(
        ["plan", "--initial", json.dumps(PLAN_INIT), "--actions", json.dumps(PLAN_ACTIONS), "--goal-key", "door_unlocked"],
        capsys,
    )
    assert rc == 0, err
    assert err == "Memory warning for action 'unlock_door': Check the key slot first\n"
    res = json.loads(out)
    assert res["memory_warnings"] == [{"action": "unlock_door", "recipe": "Check the key slot first"}]


def test_plan_no_memory_priors_suppresses_warning(capsys):
    from agent_system.memory.episodic import EpisodicMemory

    EpisodicMemory().record_recipe("unlock_door", "Check the key slot first")
    rc, out, err = _run(
        [
            "plan",
            "--initial",
            json.dumps(PLAN_INIT),
            "--actions",
            json.dumps(PLAN_ACTIONS),
            "--goal-key",
            "door_unlocked",
            "--no-memory-priors",
        ],
        capsys,
    )
    assert rc == 0, err
    assert err == ""
    assert "memory_warnings" not in json.loads(out)


def test_critic_clean_python_passes_with_full_score(tmp_path, capsys):
    f = tmp_path / "ok.py"
    f.write_text("def f(x: int) -> int:\n    return x\n", encoding="utf-8")
    rc, out, _ = _run(["critic", "--file", str(f)], capsys)
    res = json.loads(out)
    assert rc == 0
    assert res == {
        "status": "PASS",
        "score": 100.0,
        "summary": "Aggregated evaluation across 1 critics: PASS (Score: 100.0/100)",
        "diagnostics": [],
        "suggestions": [],
    }


def test_critic_strict_requires_annotations(tmp_path, capsys):
    f = tmp_path / "loose.py"
    f.write_text("def f(x):\n    return x\n", encoding="utf-8")
    rc, out, _ = _run(["critic", "--file", str(f)], capsys)
    assert rc == 0 and json.loads(out)["diagnostics"] == []
    rc, out, _ = _run(["critic", "--file", str(f), "--strict"], capsys)
    res = json.loads(out)
    assert rc == 0
    assert res["score"] == 90.0
    assert [d["code"] for d in res["diagnostics"]] == ["MISSING_RETURN_TYPE"]
    assert res["diagnostics"][0]["line"] == 1
    assert res["suggestions"] == [
        "[MISSING_RETURN_TYPE] Function 'f' lacks return type annotation. -> Suggested fix: Add return type annotation to def f(...) -> ..."
    ]


def test_critic_forbidden_import_rejects(tmp_path, capsys):
    f = tmp_path / "bad.py"
    f.write_text("import pdb\n", encoding="utf-8")
    rc, out, _ = _run(["critic", "--file", str(f)], capsys)
    res = json.loads(out)
    assert rc == 1
    assert res["status"] == "REJECT"
    assert res["score"] == 70.0
    assert res["diagnostics"] == [
        {
            "code": "FORBIDDEN_IMPORT",
            "message": "Import of forbidden module 'pdb' detected.",
            "severity": "ERROR",
            "line": 1,
            "fix": "Remove import 'pdb' and avoid debugging hooks in production code.",
        }
    ]


@pytest.mark.parametrize(
    ("name", "content", "code"),
    [
        ("rules.md", "# T\n```python\nx\n", "UNCLOSED_CODE_FENCE"),
        ("broken.markdown", "# T\n```python\nx\n", "UNCLOSED_CODE_FENCE"),
        ("data.json", '{"a": ', "INVALID_JSON"),
        ("agent_plugin.json", '{"name": "x"}', "MISSING_REQUIRED_FIELD"),
        ("manifest.json", '{"name": "x"}', "MISSING_REQUIRED_FIELD"),
        ("code.py", '{"a": ', "PYTHON_SYNTAX_ERROR"),
    ],
)
def test_critic_extension_routes_to_matching_critic(tmp_path, capsys, name, content, code):
    f = tmp_path / name
    f.write_text(content, encoding="utf-8")
    rc, out, _ = _run(["critic", "--file", str(f)], capsys)
    res = json.loads(out)
    assert rc == 1
    assert code in [d["code"] for d in res["diagnostics"]]


@pytest.mark.parametrize(
    ("content", "code"),
    [
        ("# T\n```\n", "UNCLOSED_CODE_FENCE"),  # content starts with "# " -> markdown
        ('{"rules_path": "a"}', "MISSING_REQUIRED_FIELD"),  # rules_path hint -> manifest
        ('{"a": 1', "INVALID_JSON"),  # brace start -> json
        ("[1", "INVALID_JSON"),  # bracket start -> json
    ],
)
def test_critic_stdin_content_sniffing(monkeypatch, capsys, content, code):
    monkeypatch.setattr(sys, "stdin", io.StringIO(content))
    rc, out, _ = _run(["critic"], capsys)
    assert rc == 1
    assert code in [d["code"] for d in json.loads(out)["diagnostics"]]


def test_critic_stdin_plain_text_falls_back_to_python(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("x = 1\n"))
    rc, out, _ = _run(["critic"], capsys)
    assert rc == 0
    assert json.loads(out)["status"] == "PASS"


def test_critic_explicit_language_overrides_detection(tmp_path, capsys):
    f = tmp_path / "y.py"
    f.write_text("import pdb\n", encoding="utf-8")
    rc, out, _ = _run(["critic", "--file", str(f), "--language", "text"], capsys)
    assert rc == 1
    assert [d["code"] for d in json.loads(out)["diagnostics"]] == ["FORBIDDEN_IMPORT"]
    rc, out, _ = _run(["critic", "--file", str(f), "--language", "json"], capsys)
    assert rc == 1
    assert [d["code"] for d in json.loads(out)["diagnostics"]] == ["INVALID_JSON"]
    rc, out, _ = _run(["critic", "--file", str(f), "--language", "markdown"], capsys)
    assert rc == 0
    assert json.loads(out)["score"] == 80.0


def test_critic_empty_input_reports_error(tmp_path, capsys):
    f = tmp_path / "empty.py"
    f.write_text("", encoding="utf-8")
    rc, out, err = _run(["critic", "--file", str(f)], capsys)
    assert rc == 1
    assert out == ""
    assert err == "Error: No artifact content provided to evaluate.\n"


def test_reflect_output_code_prints_repaired_artifact(tmp_path, capsys):
    f = tmp_path / "bad.py"
    f.write_text("import pdb\n\ndef run():\n    return 42\n", encoding="utf-8")
    rc, out, _ = _run(["reflect", "--file", str(f), "--output-code"], capsys)
    assert rc == 0
    assert out.startswith("# [Self-Reflection: removed forbidden import]")
    assert out.endswith("return 42\n")


def test_reflect_json_report_shape(tmp_path, capsys):
    f = tmp_path / "bad.py"
    f.write_text("import pdb\n\ndef run():\n    return 42\n", encoding="utf-8")
    rc, out, _ = _run(["reflect", "--file", str(f)], capsys)
    res = json.loads(out)
    assert rc == 0
    # llm_patched/requires_review: Line B security fix (LLM-accepted output is marked for review)
    assert set(res) == {"success", "iterations", "patched", "message", "final_artifact", "llm_patched", "requires_review"}
    assert res["success"] is True
    assert res["patched"] is True
    assert res["iterations"] == 2
    assert res["message"] == "Achieved passing compliance score (100.0/100) on iteration 2."


def test_reflect_clean_code_needs_no_patch(tmp_path, capsys):
    f = tmp_path / "clean.py"
    f.write_text("def f(x: int) -> int:\n    return x\n", encoding="utf-8")
    rc, out, _ = _run(["reflect", "--file", str(f), "--strict"], capsys)
    res = json.loads(out)
    assert rc == 0
    assert res["patched"] is False
    assert res["iterations"] == 1


def test_reflect_empty_input_reports_error(tmp_path, capsys):
    f = tmp_path / "empty.py"
    f.write_text("", encoding="utf-8")
    rc, out, err = _run(["reflect", "--file", str(f)], capsys)
    assert rc == 1
    assert err == "Error: No artifact provided to reflect and patch.\n"


def test_memory_index_and_search_round_trip(capsys):
    rc, out, _ = _run(["memory", "index", "--id", "doc-1", "--content", "alpha beta gamma"], capsys)
    assert rc == 0
    assert out == "Indexed document 'doc-1' into category 'general'.\n"

    rc, out, _ = _run(["memory", "index", "--id", "doc-2", "--content", "alpha delta", "--category", "notes"], capsys)
    assert out == "Indexed document 'doc-2' into category 'notes'.\n"

    rc, out, _ = _run(["memory", "search", "--query", "alpha"], capsys)
    assert rc == 0
    hits = json.loads(out)
    assert {h["id"] for h in hits} == {"doc-1", "doc-2"}
    assert set(hits[0]) == {"id", "category", "score", "content"}

    rc, out, _ = _run(["memory", "search", "--query", "alpha", "--category", "notes"], capsys)
    hits = json.loads(out)
    assert [h["id"] for h in hits] == ["doc-2"]
    assert hits[0]["category"] == "notes"
    assert hits[0]["content"] == "alpha delta"


def test_memory_search_top_k_limits_results(capsys):
    for i in range(4):
        _run(["memory", "index", "--id", f"d{i}", "--content", f"shared token {i}"], capsys)
    rc, out, _ = _run(["memory", "search", "--query", "shared", "--top-k", "2"], capsys)
    assert len(json.loads(out)) == 2
    rc, out, _ = _run(["memory", "search", "--query", "shared"], capsys)
    assert len(json.loads(out)) == 3  # default top-k


def test_memory_recipe_record_then_get(capsys):
    rc, out, _ = _run(["memory", "recipe-record", "--key", "E-42", "--recipe", "restart the worker"], capsys)
    assert rc == 0
    assert out == "Recorded recovery recipe for 'E-42'.\n"
    rc, out, _ = _run(["memory", "recipe-get", "--key", "E-42"], capsys)
    assert rc == 0
    rec = json.loads(out)
    assert rec["issue_key"] == "E-42"
    assert rec["recipe"] == "restart the worker"


def test_memory_recipe_get_missing_reports_error(capsys):
    rc, out, err = _run(["memory", "recipe-get", "--key", "nope"], capsys)
    assert rc == 1
    assert out == ""
    assert err == "No recipe found for 'nope'.\n"


@pytest.fixture
def skill_root(tmp_path):
    root = tmp_path / "skills"
    (root / "alpha").mkdir(parents=True)
    (root / "alpha" / "SKILL.md").write_text(
        "---\nname: alpha\ndescription: Alpha skill\n---\nBody of alpha skill here.\n",
        encoding="utf-8",
    )
    return root


def test_skill_list_uses_cwd_when_root_dir_omitted(skill_root, monkeypatch, capsys):
    monkeypatch.chdir(skill_root)
    rc, out, _ = _run(["skill", "list"], capsys)
    assert rc == 0
    assert json.loads(out) == ["alpha"]


def test_skill_list_and_get_with_root_dir(skill_root, capsys):
    rc, out, _ = _run(["skill", "list", "--root-dir", str(skill_root)], capsys)
    assert json.loads(out) == ["alpha"]

    rc, out, _ = _run(["skill", "get", "--name", "alpha", "--root-dir", str(skill_root)], capsys)
    assert rc == 0
    res = json.loads(out)
    assert set(res) == {"name", "description", "instructions", "path", "sha256"}
    assert res["name"] == "alpha"
    assert res["description"] == "Alpha skill"
    assert res["instructions"] == "Body of alpha skill here."
    assert Path(res["path"]).parts[-2:] == ("alpha", "SKILL.md")
    assert len(res["sha256"]) == 64


def test_skill_get_unknown_reports_error(skill_root, capsys):
    rc, out, err = _run(["skill", "get", "--name", "ghost", "--root-dir", str(skill_root)], capsys)
    assert rc == 1
    assert out == ""
    assert err == "Skill 'ghost' not found.\n"


def test_skill_inject_builds_context_and_skips_unknown(skill_root, capsys):
    rc, out, _ = _run(["skill", "inject", "--names", " alpha , ghost ", "--root-dir", str(skill_root)], capsys)
    assert rc == 0
    assert out == ("## Injected Dynamic Skills\n\n### Skill: alpha\n**Description:** Alpha skill\n\nBody of alpha skill here.\n")


def test_skill_inject_respects_max_bytes(skill_root, capsys):
    rc, out, _ = _run(["skill", "inject", "--names", "alpha", "--max-bytes", "40", "--root-dir", str(skill_root)], capsys)
    assert rc == 0
    assert len(out.encode("utf-8")) == 41  # 40-byte budget + trailing newline


def test_session_set_get_list_delete_cycle(capsys):
    rc, out, _ = _run(["session", "set", "--id", "s1", "--key", "k", "--value", "v"], capsys)
    assert rc == 0
    assert out == "Updated session 's1': k = v\n"

    rc, out, _ = _run(["session", "get", "--id", "s1"], capsys)
    assert rc == 0
    assert json.loads(out) == {"k": "v"}

    rc, out, _ = _run(["session", "list"], capsys)
    assert json.loads(out) == ["s1"]

    rc, out, _ = _run(["session", "delete", "--id", "s1"], capsys)
    assert rc == 0
    assert out == "Deleted session 's1': True\n"

    rc, out, _ = _run(["session", "delete", "--id", "s1"], capsys)
    assert out == "Deleted session 's1': False\n"


def test_session_get_unknown_reports_error(capsys):
    rc, out, err = _run(["session", "get", "--id", "zz"], capsys)
    assert rc == 1
    assert out == ""
    assert err == "Session 'zz' not found.\n"


def test_scan_text_summary_and_json(tmp_path, capsys):
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    (proj / "pyproject.toml").write_text('[project]\nname = "x"\n', encoding="utf-8")
    (proj / "src" / "app.py").write_text("def f(x):\n    return x\n", encoding="utf-8")
    (proj / "README.md").write_text("# Doc\n", encoding="utf-8")

    rc, out, _ = _run(["scan", "--root", str(proj)], capsys)
    assert rc == 0
    lines = out.splitlines()
    assert lines[0] == "=== Project Scan Summary ==="
    assert lines[1] == f"Root Path:        {proj.resolve()}"
    assert lines[2] == "Primary Language: Python"
    assert lines[3] == "Tech Stack:       Python"
    assert lines[4] == "Test Framework:   Not detected"
    assert lines[5] == "Manifest Files:   pyproject.toml"
    assert lines[6] == "Docs Found:       1 files (README.md)"
    assert lines[7] == "Rules Extracted:  0 conventions"

    rc, out, _ = _run(["scan", "--root", str(proj), "--json"], capsys)
    manifest = json.loads(out)
    assert manifest["root_path"] == str(proj.resolve())
    assert manifest["primary_language"] == "Python"


def test_scan_default_root_is_cwd(tmp_path, monkeypatch, capsys):
    (tmp_path / "main.py").write_text("x = 1\n", encoding="utf-8")
    rc, out, _ = _run(["scan", "--json"], capsys)
    assert json.loads(out)["root_path"] == str(tmp_path.resolve())


def test_init_auto_json_writes_rules(tmp_path, capsys):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "pyproject.toml").write_text('[project]\nname = "x"\n', encoding="utf-8")
    rc, out, err = _run(["init", "--auto", "--root", str(proj), "--json"], capsys)
    assert rc == 0, err
    payload = json.loads(out)
    assert payload["status"] == "SUCCESS"
    assert payload["memory_only"] is False
    assert payload["rules_path"] == str(proj / ".agent" / "rules.md")
    assert (proj / "AGENTS.md").exists()
    assert set(payload) >= {"rules_bytes", "chunks_indexed", "files_skipped", "chunks_skipped", "manifest"}


def test_init_auto_text_summary(tmp_path, capsys):
    proj = tmp_path / "proj"
    proj.mkdir()
    rc, out, _ = _run(["init", "--auto", "--root", str(proj)], capsys)
    assert rc == 0
    assert out.startswith(f"Successfully initialized project in '{proj}':\n- Tier 1 Rules: {proj / '.agent' / 'rules.md'} (")


def test_init_memory_only_skips_rules_files(tmp_path, capsys):
    proj = tmp_path / "proj"
    proj.mkdir()
    rc, out, _ = _run(["init", "--auto", "--memory-only", "--root", str(proj), "--json"], capsys)
    payload = json.loads(out)
    assert rc == 0
    assert payload["memory_only"] is True
    assert payload["rules_path"] is None
    assert not (proj / "AGENTS.md").exists()
    assert not (proj / "agent_plugin.json").exists()


def test_init_root_wins_over_target_dir(tmp_path, capsys):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    rc, out, _ = _run(["init", "--auto", "--root", str(a), "--target-dir", str(b), "--json"], capsys)
    assert json.loads(out)["rules_path"] == str(a / ".agent" / "rules.md")
    assert not (b / ".agent").exists()


def test_init_target_dir_used_when_root_missing(tmp_path, capsys):
    b = tmp_path / "b"
    b.mkdir()
    rc, out, _ = _run(["init", "--auto", "--target-dir", str(b), "--json"], capsys)
    assert json.loads(out)["rules_path"] == str(b / ".agent" / "rules.md")


def test_install_print_instruction_outputs_universal_instruction(capsys):
    rc, out, _ = _run(["install", "--print-instruction"], capsys)
    assert rc == 0
    assert out == UNIVERSAL_SYSTEM_INSTRUCTION


def test_install_dry_run_text_summary(capsys):
    rc, out, _ = _run(["install", "--dry-run", "--target", "mcp"], capsys)
    assert rc == 0
    assert out.startswith("[DRY-RUN] Agent Environment Installation Summary:\n")
    assert "\n1. Model Context Protocol (MCP) Servers:\n" in out
    assert "\n2. Global System Instructions & Rules:\n" in out
    assert out.endswith("Installation complete. Restart your AI client (Claude Desktop / Cursor) to activate.\n")
    assert "  - Cursor: " in out


def test_install_dry_run_json_summary(capsys):
    rc, out, _ = _run(["install", "--dry-run", "--json", "--target", "mcp"], capsys)
    assert rc == 0
    res = json.loads(out)
    assert set(res) >= {"mcp_installed", "rules_installed"}
    assert {item["client"] for item in res["mcp_installed"]} >= {"Cursor", "Claude Desktop"}


def test_install_non_dry_run_text_has_no_prefix(monkeypatch, capsys):
    from agent_system.sdk import installer

    calls = {}

    def fake_install(target, dry_run):
        calls["args"] = (target, dry_run)
        return {"mcp_installed": [{"client": "C", "path": "/p", "status": "OK"}], "rules_installed": []}

    monkeypatch.setattr(installer, "install_agent_environment", fake_install)
    rc, out, _ = _run(["install", "--target", "cursor"], capsys)
    assert rc == 0
    assert calls["args"] == ("cursor", False)
    assert out.startswith("Agent Environment Installation Summary:\n")
    assert "  - C: /p (OK)\n" in out


def test_doctor_exit_code_follows_ok_flag(monkeypatch, capsys):
    monkeypatch.setattr(doctor, "run", lambda: {"ok": False, "checks": []})
    monkeypatch.setattr(doctor, "render", lambda report: "RENDERED-FAIL\n")
    rc, out, _ = _run(["doctor"], capsys)
    assert rc == 1
    assert out == "RENDERED-FAIL\n"

    monkeypatch.setattr(doctor, "run", lambda: {"ok": True, "checks": []})
    rc, out, _ = _run(["doctor"], capsys)
    assert rc == 0


def test_doctor_json_emits_report(monkeypatch, capsys):
    report = {"ok": False, "checks": [{"name": "db", "ok": False}]}
    monkeypatch.setattr(doctor, "run", lambda: report)
    rc, out, _ = _run(["doctor", "--json"], capsys)
    assert rc == 1
    assert out == json.dumps(report, indent=2) + "\n"


def test_mcp_passes_root_to_server(monkeypatch, capsys):
    seen = {}

    class _FakeServer:
        def __init__(self, root_path):
            seen["root"] = root_path

        def run_stdio(self):
            seen["ran"] = True

    monkeypatch.setattr("agent_system.cli.commands.project.MCPServer", _FakeServer)
    rc, _, _ = _run(["mcp"], capsys)
    assert rc == 0 and seen == {"root": ".", "ran": True}
    _run(["mcp", "--root", "/srv/x"], capsys)
    assert seen["root"] == "/srv/x"


def test_metrics_json_reads_handoff_files(tmp_path, capsys):
    (tmp_path / "claude-progress.txt").write_text("status: context at 42% now\n", encoding="utf-8")
    (tmp_path / "features.json").write_text(
        json.dumps({"features": [{"status": "done"}, {"status": "todo"}, {"status": "done"}, {"status": "done"}]}),
        encoding="utf-8",
    )
    rc, out, _ = _run(["metrics", "--json"], capsys)
    assert rc == 0
    rows = {row["name"]: row for row in json.loads(out)}
    assert rows["context_usage_pct"]["value"] == 42.0
    assert rows["self_verification_rate"]["value"] == 0.75
    assert rows["tool_count"]["value"] == 12.0


def test_metrics_context_override_is_capped(capsys):
    rc, out, _ = _run(["metrics", "--json", "--context-pct", "150"], capsys)
    rows = {row["name"]: row for row in json.loads(out)}
    assert rows["context_usage_pct"]["value"] == 99.0


def test_metrics_text_dashboard_sections(capsys):
    rc, out, _ = _run(["metrics"], capsys)
    assert rc == 0
    assert out.startswith("=== Agent System — KPI Dashboard ===\n")
    assert "=== Runtime Telemetry (MCP in-process) ===\n" in out
    assert "=== flow retry ceiling ===\n" in out
    assert "  parallel  FLOW loop: max " in out
    assert "  single-agent loop  : max " in out
    assert "handoff after " in out


class _FakeTelemetry:
    def __init__(self, by_tool):
        self._by_tool = by_tool

    def snapshot(self):
        return {"by_tool": self._by_tool}


def test_metrics_by_tool_empty_json_and_text(monkeypatch, capsys):
    # The default collector is process-global; pin it empty so other tests' dispatches don't leak in.
    monkeypatch.setattr("agent_system.cli.commands.system.get_default_telemetry", lambda: _FakeTelemetry({}))
    rc, out, _ = _run(["metrics", "--by-tool", "--json"], capsys)
    assert rc == 0
    assert json.loads(out) == {}
    rc, out, _ = _run(["metrics", "--by-tool"], capsys)
    assert rc == 0
    assert out == "=== Per-Tool Telemetry (v0.5) ===\n  (no MCP dispatches recorded in this process)\n"


def test_metrics_by_tool_rows_render_sorted(monkeypatch, capsys):
    by_tool = {
        "zeta": {"calls": 2, "total_bytes": 40, "avg_bytes": 20, "max_bytes": 30, "utilization_avg": 0.5},
        "alpha": {"calls": 1, "total_bytes": 7, "avg_bytes": 7, "max_bytes": 7, "utilization_avg": 0.25},
    }
    monkeypatch.setattr("agent_system.cli.commands.system.get_default_telemetry", lambda: _FakeTelemetry(by_tool))
    rc, out, _ = _run(["metrics", "--by-tool", "--json"], capsys)
    assert json.loads(out) == by_tool
    rc, out, _ = _run(["metrics", "--by-tool"], capsys)
    assert rc == 0
    assert out.splitlines() == [
        "=== Per-Tool Telemetry (v0.5) ===",
        f"  {'alpha':<28} calls=1  avg_bytes=7  utilization_avg=0.25",
        f"  {'zeta':<28} calls=2  avg_bytes=20  utilization_avg=0.5",
    ]


def _help_text(parser: argparse.ArgumentParser, monkeypatch) -> str:
    """Render help with a fixed 80-column width and OS/Python-independent labels.

    argparse wraps to shutil.get_terminal_size(), which varies by terminal and OS,
    so the width is pinned explicitly. Python <3.10 prints "optional arguments:"
    where 3.10+ prints "options:"; CRLF can appear on Windows consoles.
    """
    monkeypatch.setattr(shutil, "get_terminal_size", lambda fallback=(80, 24): os.terminal_size((80, 24)))
    text = parser.format_help()
    return text.replace("optional arguments:", "options:").replace("\r\n", "\n")


def _parser_for(key: str) -> argparse.ArgumentParser:
    parser = build_parser()
    if key == "<root>":
        return parser
    for name in key.split():
        sub = next(a for a in parser._actions if isinstance(getattr(a, "choices", None), dict) and name in a.choices)
        parser = sub.choices[name]
    return parser


@pytest.mark.parametrize("key", sorted(_HELP))
def test_help_text_matches_snapshot(key, monkeypatch):
    # Every subcommand's rendered help (flags, help strings, metavars, prog) is pinned.
    assert _help_text(_parser_for(key), monkeypatch) == _HELP[key]
