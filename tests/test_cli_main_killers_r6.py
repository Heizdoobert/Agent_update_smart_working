"""Parser-contract killers for cli.main.build_parser and main dispatch (mutation round 6).

``build_parser`` is the CLI's public interface: every subcommand, flag, default,
choice, requiredness, type and help string. ``EXPECTED_TABLE`` pins that
interface row by row; a mutant changing any of them changes a row. The walk
uses argparse's public ``_actions`` list and ``_SubParsersAction`` marker.
Dispatch tests drive ``main`` with a real argv and check the exit code and
the wizard branch through the module's own ``OnboardingWizard`` name.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

import pytest

from agent_system.cli import main as cli_main
from agent_system.cli.main import build_parser, main


def _walk(parser: argparse.ArgumentParser, path: tuple[str, ...], out: list[tuple[Any, ...]]) -> None:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            out.append(("SUB", path, action.dest, bool(action.required)))
            helps = {c.dest: c.help for c in action._choices_actions}
            for name, sub in action.choices.items():
                out.append(("CHOICE", path, name, helps[name]))
                _walk(sub, (*path, name), out)
            continue
        if isinstance(action, (argparse._HelpAction, argparse._VersionAction)):
            continue
        out.append(
            (
                type(action).__name__,
                path,
                tuple(action.option_strings),
                action.dest,
                action.required,
                repr(action.default),
                repr(action.choices) if action.choices is not None else None,
                getattr(action.type, "__name__", None) if action.type else None,
                action.nargs,
                action.help,
            )
        )


EXPECTED_TABLE: list[tuple[Any, ...]] = [
    ('SUB', (), 'command', True),
    ('CHOICE', (), 'doctor', 'Health report: memory DB, embeddings, MCP clients, flow-task bridge'),
    ('_StoreTrueAction', ('doctor',), ('--json',), 'json', False, 'False', None, None, 0, 'Output machine-readable JSON'),
    ('CHOICE', (), 'install', 'Install System Instructions and MCP server into AI clients (Claude Desktop, Cursor, etc.)'),
    ('_StoreAction', ('install',), ('--target',), 'target', False, "'all'", "['all', 'agy', 'antigravity', 'claude', 'cursor', 'windsurf', 'hermes', 'opencode', 'mcp', 'rules', 'hooks']", None, None, 'Target client or component (default: all; hooks = Claude Code hooks, never part of all)'),
    ('_StoreTrueAction', ('install',), ('--dry-run',), 'dry_run', False, 'False', None, None, 0, 'Preview changes without modifying config files'),
    ('_StoreTrueAction', ('install',), ('--print-instruction',), 'print_instruction', False, 'False', None, None, 0, 'Print the Universal System Instruction markdown to stdout'),
    ('_StoreTrueAction', ('install',), ('--json',), 'json', False, 'False', None, None, 0, 'Output installation summary as JSON'),
    ('CHOICE', (), 'init', 'Bootstrap project SDK configuration interactively or via auto-scan'),
    ('_StoreAction', ('init',), ('--target-dir',), 'target_dir', False, 'None', None, None, None, 'Target project directory'),
    ('_StoreAction', ('init',), ('--root',), 'root', False, 'None', None, None, None, 'Target project root directory'),
    ('_StoreTrueAction', ('init',), ('--auto',), 'auto', False, 'False', None, None, 0, 'Auto-scan and initialize brownfield project without prompts'),
    ('_StoreTrueAction', ('init',), ('--json',), 'json', False, 'False', None, None, 0, 'Output initialization result as JSON'),
    ('_StoreTrueAction', ('init',), ('--force',), 'force', False, 'False', None, None, 0, 'Re-index every doc, bypass incremental fingerprint skip'),
    ('_StoreTrueAction', ('init',), ('--memory-only',), 'memory_only', False, 'False', None, None, 0, 'Only write Tier-2 memory (SQLite); do NOT create AGENTS.md / agent_plugin.json in the target repo'),
    ('CHOICE', (), 'scan', 'Scan codebase and extract manifest/rules'),
    ('_StoreAction', ('scan',), ('--root',), 'root', False, "'.'", None, None, None, 'Root directory to scan'),
    ('_StoreTrueAction', ('scan',), ('--json',), 'json', False, 'False', None, None, 0, 'Output machine-readable JSON'),
    ('CHOICE', (), 'mcp', 'Run Model Context Protocol (MCP) JSON-RPC 2.0 stdio server'),
    ('_StoreAction', ('mcp',), ('--root',), 'root', False, "'.'", None, None, None, 'Root directory for tools context'),
    ('CHOICE', (), 'plan', 'Synthesize action plan via A* or MCTS'),
    ('_StoreAction', ('plan',), ('--initial',), 'initial', False, 'None', None, None, None, "Path to initial state JSON or '-' for stdin"),
    ('_StoreAction', ('plan',), ('--actions',), 'actions', False, 'None', None, None, None, 'Path to actions JSON (optional if provided by plugin)'),
    ('_StoreAction', ('plan',), ('--goal-key',), 'goal_key', True, 'None', None, None, None, 'State attribute key denoting goal'),
    ('_StoreAction', ('plan',), ('--goal-value',), 'goal_value', False, 'None', None, None, None, 'State attribute value denoting goal'),
    ('_StoreAction', ('plan',), ('--method',), 'method', False, "'astar'", "['astar', 'mcts']", None, None, 'Planning method'),
    ('_StoreAction', ('plan',), ('--simulations',), 'simulations', False, '50', None, 'int', None, 'MCTS rollout simulations'),
    ('_StoreAction', ('plan',), ('--max-depth',), 'max_depth', False, '15', None, 'int', None, 'Max rollout depth'),
    ('_StoreTrueAction', ('plan',), ('--no-memory-priors',), 'no_memory_priors', False, 'False', None, None, 0, 'Disable Semantic/Episodic memory experience priors (on by default)'),
    ('CHOICE', (), 'critic', 'Audit artifact compliance with static rules'),
    ('_StoreAction', ('critic',), ('--file',), 'file', False, "'-'", None, None, None, "Path to artifact file or '-' for stdin"),
    ('_StoreAction', ('critic',), ('--language',), 'language', False, "'auto'", "['auto', 'python', 'json', 'markdown', 'manifest', 'text']", None, None, 'Target language/format to evaluate (default: auto)'),
    ('_StoreTrueAction', ('critic',), ('--strict',), 'strict', False, 'False', None, None, 0, 'Require type annotations'),
    ('CHOICE', (), 'reflect', 'In-memory self-reflection and auto-patching'),
    ('_StoreAction', ('reflect',), ('--file',), 'file', False, "'-'", None, None, None, "Path to artifact file or '-' for stdin"),
    ('_StoreAction', ('reflect',), ('--max-iterations',), 'max_iterations', False, '3', None, 'int', None, 'Max repair iterations (<=5)'),
    ('_StoreTrueAction', ('reflect',), ('--strict',), 'strict', False, 'False', None, None, 0, 'Require type annotations'),
    ('_StoreTrueAction', ('reflect',), ('--output-code',), 'output_code', False, 'False', None, None, 0, 'Output raw repaired code only'),
    ('_StoreAction', ('reflect',), ('--task-id',), 'task_id', False, 'None', None, None, None, 'Optional task ID linked to the persisted reflection insight'),
    ('_StoreAction', ('reflect',), ('--issue-key',), 'issue_key', False, 'None', None, None, None, 'Optional issue key for the auto-recovery recipe in episodic memory'),
    ('CHOICE', (), 'memory', 'Semantic and Episodic memory management'),
    ('SUB', ('memory',), 'memory_action', True),
    ('CHOICE', ('memory',), 'index', 'Index document into semantic search'),
    ('_StoreAction', ('memory', 'index'), ('--id',), 'id', True, 'None', None, None, None, 'Document ID'),
    ('_StoreAction', ('memory', 'index'), ('--content',), 'content', True, 'None', None, None, None, 'Document text'),
    ('_StoreAction', ('memory', 'index'), ('--category',), 'category', False, "'general'", None, None, None, 'Category tag'),
    ('_StoreAction', ('memory', 'index'), ('--root',), 'root', False, "'.'", None, None, None, 'Checkout the document belongs to (default: cwd; its git root is stored)'),
    ('CHOICE', ('memory',), 'search', 'BM25 search over semantic memory'),
    ('_StoreAction', ('memory', 'search'), ('--query',), 'query', True, 'None', None, None, None, 'Search query'),
    ('_StoreAction', ('memory', 'search'), ('--category',), 'category', False, 'None', None, None, None, 'Filter category'),
    ('_StoreAction', ('memory', 'search'), ('--top-k',), 'top_k', False, '3', None, 'int', None, 'Max results'),
    ('_StoreTrueAction', ('memory', 'search'), ('--expand-parents',), 'expand_parents', False, 'False', None, None, 0, 'Expand top-3 with parent trace/recipe context'),
    ('_StoreTrueAction', ('memory', 'search'), ('--deep',), 'deep', False, 'False', None, None, 0, 'Also return graph neighbours of the top 3 (slower)'),
    ('_StoreAction', ('memory', 'search'), ('--root',), 'root', False, "'.'", None, None, None, 'Search this checkout (default: cwd)'),
    ('_StoreTrueAction', ('memory', 'search'), ('--all',), 'all', False, 'False', None, None, 0, 'Search every checkout. Outside a git repo nothing is filtered (all checkouts are searched).'),
    ('CHOICE', ('memory',), 'recipe-record', 'Record recovery recipe'),
    ('_StoreAction', ('memory', 'recipe-record'), ('--key',), 'key', True, 'None', None, None, None, 'Error or issue key'),
    ('_StoreAction', ('memory', 'recipe-record'), ('--recipe',), 'recipe', True, 'None', None, None, None, 'Recovery recipe description'),
    ('_StoreAction', ('memory', 'recipe-record'), ('--root',), 'root', False, "'.'", None, None, None, 'Checkout the recipe belongs to (default: cwd; its git root is stored)'),
    ('CHOICE', ('memory',), 'recipe-get', 'Lookup recovery recipe'),
    ('_StoreAction', ('memory', 'recipe-get'), ('--key',), 'key', True, 'None', None, None, None, 'Error or issue key'),
    ('_StoreAction', ('memory', 'recipe-get'), ('--root',), 'root', False, "'.'", None, None, None, 'Checkout to read (default: cwd)'),
    ('CHOICE', ('memory',), 'rebuild-graph', 'Rebuild similarity edges from stored embeddings (offline)'),
    ('_StoreAction', ('memory', 'rebuild-graph'), ('--root',), 'root', False, "'.'", None, None, None, 'Workspace whose memory DB is rebuilt (default: cwd)'),
    ('CHOICE', ('memory',), 'map', 'Write short folder notes of a git project (one Haiku call when it changed)'),
    ('_StoreAction', ('memory', 'map'), ('--root',), 'root', False, "'.'", None, None, None, 'Project to map (default: cwd; its git root is mapped)'),
    ('CHOICE', ('memory',), 'inbox-add', 'Screen one memory proposal and add it to the inbox'),
    ('_StoreAction', ('memory', 'inbox-add'), ('--text',), 'text', True, 'None', None, None, None, 'Proposed memory text'),
    ('_StoreAction', ('memory', 'inbox-add'), ('--source',), 'source', True, 'None', None, None, None, 'Where the proposal came from (session, task id)'),
    ('_StoreAction', ('memory', 'inbox-add'), ('--db',), 'db', False, 'None', None, None, None, 'Inbox database (default: /var/lib/agent-bridge/memory/inbox/inbox.db)'),
    ('CHOICE', ('memory',), 'inbox-import', 'Import JSONL proposals into the inbox'),
    ('_StoreAction', ('memory', 'inbox-import'), ('--file',), 'file', True, 'None', None, None, None, 'JSONL file, one {"text","source","kind"?,"key"?} per line'),
    ('_StoreAction', ('memory', 'inbox-import'), ('--db',), 'db', False, 'None', None, None, None, 'Inbox database (default: /var/lib/agent-bridge/memory/inbox/inbox.db)'),
    ('CHOICE', ('memory',), 'review', 'List, show or approve inbox proposals (approving needs a human terminal)'),
    ('_StoreAction', ('memory', 'review'), ('--show',), 'show', False, 'None', None, None, None, 'Show one pending row in full'),
    ('_StoreAction', ('memory', 'review'), ('--approve',), 'approve', False, 'None', None, None, None, 'Approve one row after a prompt'),
    ('_StoreTrueAction', ('memory', 'review'), ('--approve-all',), 'approve_all', False, 'False', None, None, 0, 'Approve every row that passed the screen, after a prompt'),
    ('_StoreAction', ('memory', 'review'), ('--inbox',), 'inbox', False, 'None', None, None, None, 'Inbox database (default: /var/lib/agent-bridge/memory/inbox/inbox.db)'),
    ('_StoreAction', ('memory', 'review'), ('--approved',), 'approved', False, 'None', None, None, None, 'Approved database (default: /var/lib/agent-bridge/memory/approved/approved.db)'),
    ('CHOICE', (), 'skill', 'Dynamic skill discovery and injection'),
    ('SUB', ('skill',), 'skill_action', True),
    ('CHOICE', ('skill',), 'list', 'List registered skills'),
    ('_StoreAction', ('skill', 'list'), ('--root-dir',), 'root_dir', False, 'None', None, None, None, 'Root directory to scan'),
    ('CHOICE', ('skill',), 'get', 'Get skill details'),
    ('_StoreAction', ('skill', 'get'), ('--name',), 'name', True, 'None', None, None, None, 'Skill name'),
    ('_StoreAction', ('skill', 'get'), ('--root-dir',), 'root_dir', False, 'None', None, None, None, 'Root directory'),
    ('CHOICE', ('skill',), 'inject', 'Build bounded skill prompt context'),
    ('_StoreAction', ('skill', 'inject'), ('--names',), 'names', True, 'None', None, None, None, 'Comma-separated skill names'),
    ('_StoreAction', ('skill', 'inject'), ('--max-bytes',), 'max_bytes', False, '3072', None, 'int', None, 'Max bytes budget (<3KB)'),
    ('_StoreAction', ('skill', 'inject'), ('--root-dir',), 'root_dir', False, 'None', None, None, None, 'Root directory'),
    ('CHOICE', (), 'session', 'Session token management across commands'),
    ('SUB', ('session',), 'session_action', True),
    ('CHOICE', ('session',), 'list', 'List all active sessions'),
    ('CHOICE', ('session',), 'get', 'Get session data'),
    ('_StoreAction', ('session', 'get'), ('--id',), 'id', True, 'None', None, None, None, 'Session ID'),
    ('CHOICE', ('session',), 'set', 'Set session key-value'),
    ('_StoreAction', ('session', 'set'), ('--id',), 'id', True, 'None', None, None, None, 'Session ID'),
    ('_StoreAction', ('session', 'set'), ('--key',), 'key', True, 'None', None, None, None, 'Key'),
    ('_StoreAction', ('session', 'set'), ('--value',), 'value', True, 'None', None, None, None, 'Value'),
    ('CHOICE', ('session',), 'delete', 'Delete session'),
    ('_StoreAction', ('session', 'delete'), ('--id',), 'id', True, 'None', None, None, None, 'Session ID'),
    ('CHOICE', (), 'metrics', 'KPI dashboard (context, KV-cache, rollback, verification, retry ceiling)'),
    ('_StoreTrueAction', ('metrics',), ('--json',), 'json', False, 'False', None, None, 0, 'Machine-readable JSON output'),
    ('_StoreTrueAction', ('metrics',), ('--by-tool',), 'by_tool', False, 'False', None, None, 0, 'Per-tool MCP telemetry breakdown (v0.5)'),
    ('_StoreAction', ('metrics',), ('--context-pct',), 'context_pct', False, 'None', None, 'int', None, 'Override context usage %% (default: read from claude-progress.txt)'),
]


def test_parser_program_name_and_description_are_exact() -> None:
    parser = build_parser()
    assert parser.prog == "agent-system"
    assert parser.description == "Cognitive Agent Framework CLI: Reasoning, Reflection, Memory & Skills"


def test_parser_interface_table_matches_pinned_contract() -> None:
    rows: list[tuple[Any, ...]] = []
    _walk(build_parser(), (), rows)
    assert len(rows) == len(EXPECTED_TABLE)
    for got, want in zip(rows, EXPECTED_TABLE, strict=True):
        assert got == want


def test_parser_subcommand_set_is_pinned() -> None:
    rows: list[tuple[Any, ...]] = []
    _walk(build_parser(), (), rows)
    top = [r[2] for r in rows if r[0] == "CHOICE" and r[1] == ()]
    assert top == ["doctor", "install", "init", "scan", "mcp", "plan", "critic", "reflect", "memory", "skill", "session", "metrics"]


def test_metrics_tool_surface_default_is_subcommand_count() -> None:
    args = build_parser().parse_args(["metrics"])
    assert args.tool_surface == 12


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["session"], "the following arguments are required: session_action"),
        (["memory"], "the following arguments are required: memory_action"),
        (["skill"], "the following arguments are required: skill_action"),
        (["plan", "--goal-key", "x", "--method", "bfs"], "argument --method: invalid choice: 'bfs' (choose from 'astar', 'mcts')"),
        (["critic", "--language", "rust"], "argument --language: invalid choice: 'rust' (choose from 'auto', 'python', 'json', 'markdown', 'manifest', 'text')"),
        (["install", "--target", "vscode"], "argument --target: invalid choice: 'vscode' (choose from 'all', 'agy', 'antigravity', 'claude', 'cursor', 'windsurf', 'hermes', 'opencode', 'mcp', 'rules', 'hooks')"),
        (["memory", "index", "--id", "d"], "the following arguments are required: --content"),
        (["session", "set", "--id", "s", "--key", "k"], "the following arguments are required: --value"),
        (["plan"], "the following arguments are required: --goal-key"),
        (["plan", "--goal-key", "x", "--simulations", "many"], "argument --simulations: invalid int value: 'many'"),
    ],
)
def test_usage_errors_are_exact(capsys: pytest.CaptureFixture[str], argv: list[str], message: str) -> None:
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2
    assert message in capsys.readouterr().err


def test_main_reads_sys_argv_when_argv_is_none(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["agent-system", "--version"])
    with pytest.raises(SystemExit) as exc:
        main(None)
    assert exc.value.code == 0
    from agent_system import __version__

    assert capsys.readouterr().out == f"agent-system {__version__}\n"


class _FakeWizard:
    """Stand-in for the interactive onboarding wizard; records the calls main makes."""

    interactive = True
    needed = True
    result = True
    runs = 0

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    def is_interactive(self) -> bool:
        return type(self).interactive

    def is_needed(self) -> bool:
        return type(self).needed

    def run(self) -> bool:
        type(self).runs += 1
        return type(self).result


@pytest.fixture
def wizard(monkeypatch: pytest.MonkeyPatch) -> type[_FakeWizard]:
    fake = type("Wizard", (_FakeWizard,), {"interactive": True, "needed": True, "result": True, "runs": 0})
    monkeypatch.setattr(cli_main, "OnboardingWizard", fake)
    return fake


def test_bare_invocation_runs_wizard_and_returns_success(wizard: type[_FakeWizard], capsys: pytest.CaptureFixture[str]) -> None:
    rc = main([])
    assert rc == 0
    assert wizard.runs == 1
    assert capsys.readouterr().out == ""


def test_bare_invocation_wizard_failure_returns_one(wizard: type[_FakeWizard], capsys: pytest.CaptureFixture[str]) -> None:
    wizard.result = False
    rc = main([])
    assert rc == 1
    assert wizard.runs == 1
    assert capsys.readouterr().out == ""


def test_bare_invocation_skips_wizard_when_not_needed(wizard: type[_FakeWizard], capsys: pytest.CaptureFixture[str]) -> None:
    wizard.needed = False
    rc = main([])
    assert rc == 0
    assert wizard.runs == 0
    assert capsys.readouterr().out == build_parser().format_help()


def test_bare_invocation_non_interactive_prints_help(wizard: type[_FakeWizard], capsys: pytest.CaptureFixture[str]) -> None:
    wizard.interactive = False
    rc = main([])
    assert rc == 0
    assert wizard.runs == 0
    assert capsys.readouterr().out == build_parser().format_help()

