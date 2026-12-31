"""Unified CLI Toolkit for Agent System (agent-system)."""

from __future__ import annotations

import argparse
import sys

from agent_system import __version__
from agent_system.cli.commands.common import _read_input  # noqa: F401  (re-exported for callers)
from agent_system.cli.commands.memory import cmd_memory, cmd_skill
from agent_system.cli.commands.project import cmd_init, cmd_install, cmd_mcp, cmd_scan
from agent_system.cli.commands.reasoning import cmd_plan
from agent_system.cli.commands.reflection import cmd_critic, cmd_reflect
from agent_system.cli.commands.session import cmd_session
from agent_system.cli.commands.system import cmd_doctor, cmd_metrics
from agent_system.sdk.wizard import OnboardingWizard
from agent_system.utf8 import utf8_stdio


def build_parser() -> argparse.ArgumentParser:
    # Xây dựng CLI: mỗi subcommand gắn với một hàm cmd_* qua set_defaults(func=...)
    parser = argparse.ArgumentParser(
        prog="agent-system",
        description="Cognitive Agent Framework CLI: Reasoning, Reflection, Memory & Skills",
    )
    parser.add_argument("--version", action="version", version=f"agent-system {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_doc = subparsers.add_parser("doctor", help="Health report: memory DB, embeddings, MCP clients, flow-task bridge")
    p_doc.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_doc.set_defaults(func=cmd_doctor)

    # 0.0 Install
    p_install = subparsers.add_parser(
        "install", help="Install System Instructions and MCP server into AI clients (Claude Desktop, Cursor, etc.)"
    )
    p_install.add_argument(
        "--target",
        choices=["all", "agy", "antigravity", "claude", "cursor", "windsurf", "hermes", "opencode", "mcp", "rules", "hooks"],
        default="all",
        help="Target client or component (default: all; hooks = Claude Code hooks, never part of all)",
    )
    p_install.add_argument("--dry-run", action="store_true", help="Preview changes without modifying config files")
    p_install.add_argument("--print-instruction", action="store_true", help="Print the Universal System Instruction markdown to stdout")
    p_install.add_argument("--json", action="store_true", help="Output installation summary as JSON")
    p_install.set_defaults(func=cmd_install)

    # 0. Init
    p_init = subparsers.add_parser("init", help="Bootstrap project SDK configuration interactively or via auto-scan")
    p_init.add_argument("--target-dir", default=None, help="Target project directory")
    p_init.add_argument("--root", default=None, help="Target project root directory")
    p_init.add_argument("--auto", action="store_true", help="Auto-scan and initialize brownfield project without prompts")
    p_init.add_argument("--json", action="store_true", help="Output initialization result as JSON")
    # v0.5.1 — incremental bootstrap (both default False → back-compat)
    p_init.add_argument(
        "--force",
        action="store_true",
        help="Re-index every doc, bypass incremental fingerprint skip",
    )
    p_init.add_argument(
        "--memory-only",
        action="store_true",
        help="Only write Tier-2 memory (SQLite); do NOT create AGENTS.md / agent_plugin.json in the target repo",
    )
    p_init.set_defaults(func=cmd_init)

    # 0.1 Scan
    p_scan = subparsers.add_parser("scan", help="Scan codebase and extract manifest/rules")
    p_scan.add_argument("--root", default=".", help="Root directory to scan")
    p_scan.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_scan.set_defaults(func=cmd_scan)

    # 0.2 MCP Server
    p_mcp = subparsers.add_parser("mcp", help="Run Model Context Protocol (MCP) JSON-RPC 2.0 stdio server")
    p_mcp.add_argument("--root", default=".", help="Root directory for tools context")
    p_mcp.set_defaults(func=cmd_mcp)

    # 1. Plan
    p_plan = subparsers.add_parser("plan", help="Synthesize action plan via A* or MCTS")
    p_plan.add_argument("--initial", help="Path to initial state JSON or '-' for stdin")
    p_plan.add_argument("--actions", default=None, help="Path to actions JSON (optional if provided by plugin)")
    p_plan.add_argument("--goal-key", required=True, help="State attribute key denoting goal")
    p_plan.add_argument("--goal-value", default=None, help="State attribute value denoting goal")
    p_plan.add_argument("--method", choices=["astar", "mcts"], default="astar", help="Planning method")
    p_plan.add_argument("--simulations", type=int, default=50, help="MCTS rollout simulations")
    p_plan.add_argument("--max-depth", type=int, default=15, help="Max rollout depth")
    p_plan.add_argument(
        "--no-memory-priors",
        action="store_true",
        help="Disable Semantic/Episodic memory experience priors (on by default)",
    )
    p_plan.set_defaults(func=cmd_plan)

    # 2. Critic
    p_critic = subparsers.add_parser("critic", help="Audit artifact compliance with static rules")
    p_critic.add_argument("--file", default="-", help="Path to artifact file or '-' for stdin")
    p_critic.add_argument(
        "--language",
        choices=["auto", "python", "json", "markdown", "manifest", "text"],
        default="auto",
        help="Target language/format to evaluate (default: auto)",
    )
    p_critic.add_argument("--strict", action="store_true", help="Require type annotations")
    p_critic.set_defaults(func=cmd_critic)

    # 3. Reflect
    p_reflect = subparsers.add_parser("reflect", help="In-memory self-reflection and auto-patching")
    p_reflect.add_argument("--file", default="-", help="Path to artifact file or '-' for stdin")
    p_reflect.add_argument("--max-iterations", type=int, default=3, help="Max repair iterations (<=5)")
    p_reflect.add_argument("--strict", action="store_true", help="Require type annotations")
    p_reflect.add_argument("--output-code", action="store_true", help="Output raw repaired code only")
    p_reflect.add_argument("--task-id", default=None, help="Optional task ID linked to the persisted reflection insight")
    p_reflect.add_argument("--issue-key", default=None, help="Optional issue key for the auto-recovery recipe in episodic memory")
    p_reflect.set_defaults(func=cmd_reflect)

    # 4. Memory
    p_mem = subparsers.add_parser("memory", help="Semantic and Episodic memory management")
    mem_sub = p_mem.add_subparsers(dest="memory_action", required=True)

    m_idx = mem_sub.add_parser("index", help="Index document into semantic search")
    m_idx.add_argument("--id", required=True, help="Document ID")
    m_idx.add_argument("--content", required=True, help="Document text")
    m_idx.add_argument("--category", default="general", help="Category tag")
    m_idx.add_argument("--root", default=".", help="Checkout the document belongs to (default: cwd; its git root is stored)")

    m_search = mem_sub.add_parser("search", help="BM25 search over semantic memory")
    m_search.add_argument("--query", required=True, help="Search query")
    m_search.add_argument("--category", default=None, help="Filter category")
    m_search.add_argument("--top-k", type=int, default=3, help="Max results")
    m_search.add_argument("--expand-parents", action="store_true", help="Expand top-3 with parent trace/recipe context")
    m_search.add_argument("--deep", action="store_true", help="Also return graph neighbours of the top 3 (slower)")
    m_search.add_argument("--root", default=".", help="Search this checkout (default: cwd)")
    m_search.add_argument(
        "--all",
        action="store_true",
        help="Search every checkout. Outside a git repo nothing is filtered (all checkouts are searched).",
    )

    m_rec_set = mem_sub.add_parser("recipe-record", help="Record recovery recipe")
    m_rec_set.add_argument("--key", required=True, help="Error or issue key")
    m_rec_set.add_argument("--recipe", required=True, help="Recovery recipe description")
    m_rec_set.add_argument("--root", default=".", help="Checkout the recipe belongs to (default: cwd; its git root is stored)")

    m_rec_get = mem_sub.add_parser("recipe-get", help="Lookup recovery recipe")
    m_rec_get.add_argument("--key", required=True, help="Error or issue key")
    m_rec_get.add_argument("--root", default=".", help="Checkout to read (default: cwd)")

    m_graph = mem_sub.add_parser("rebuild-graph", help="Rebuild similarity edges from stored embeddings (offline)")
    m_graph.add_argument("--root", default=".", help="Workspace whose memory DB is rebuilt (default: cwd)")

    m_map = mem_sub.add_parser("map", help="Write short folder notes of a git project (one Haiku call when it changed)")
    m_map.add_argument("--root", default=".", help="Project to map (default: cwd; its git root is mapped)")

    # Inbox (F-7, GAP-10): screened agent proposals, written only to inbox.db, never to agent_system.db
    m_inbox_add = mem_sub.add_parser("inbox-add", help="Screen one memory proposal and add it to the inbox")
    m_inbox_add.add_argument("--text", required=True, help="Proposed memory text")
    m_inbox_add.add_argument("--source", required=True, help="Where the proposal came from (session, task id)")
    m_inbox_add.add_argument("--db", default=None, help="Inbox database (default: /var/lib/agent-bridge/memory/inbox/inbox.db)")

    m_inbox_imp = mem_sub.add_parser("inbox-import", help="Import JSONL proposals into the inbox")
    m_inbox_imp.add_argument("--file", required=True, help='JSONL file, one {"text","source","kind"?,"key"?} per line')
    m_inbox_imp.add_argument("--db", default=None, help="Inbox database (default: /var/lib/agent-bridge/memory/inbox/inbox.db)")

    m_review = mem_sub.add_parser("review", help="List, show or approve inbox proposals (approving needs a human terminal)")
    m_review.add_argument("--show", metavar="SHA", default=None, help="Show one pending row in full")
    m_review.add_argument("--approve", metavar="SHA", default=None, help="Approve one row after a prompt")
    m_review.add_argument("--approve-all", action="store_true", help="Approve every row that passed the screen, after a prompt")
    m_review.add_argument("--inbox", default=None, help="Inbox database (default: /var/lib/agent-bridge/memory/inbox/inbox.db)")
    m_review.add_argument("--approved", default=None, help="Approved database (default: /var/lib/agent-bridge/memory/approved/approved.db)")
    p_mem.set_defaults(func=cmd_memory)

    # 5. Skill
    p_skill = subparsers.add_parser("skill", help="Dynamic skill discovery and injection")
    skill_sub = p_skill.add_subparsers(dest="skill_action", required=True)

    s_list = skill_sub.add_parser("list", help="List registered skills")
    s_list.add_argument("--root-dir", default=None, help="Root directory to scan")

    s_get = skill_sub.add_parser("get", help="Get skill details")
    s_get.add_argument("--name", required=True, help="Skill name")
    s_get.add_argument("--root-dir", default=None, help="Root directory")

    s_inj = skill_sub.add_parser("inject", help="Build bounded skill prompt context")
    s_inj.add_argument("--names", required=True, help="Comma-separated skill names")
    s_inj.add_argument("--max-bytes", type=int, default=3072, help="Max bytes budget (<3KB)")
    s_inj.add_argument("--root-dir", default=None, help="Root directory")
    p_skill.set_defaults(func=cmd_skill)

    # 6. Session
    p_sess = subparsers.add_parser("session", help="Session token management across commands")
    sess_sub = p_sess.add_subparsers(dest="session_action", required=True)

    sess_sub.add_parser("list", help="List all active sessions")
    ss_get = sess_sub.add_parser("get", help="Get session data")
    ss_get.add_argument("--id", required=True, help="Session ID")
    ss_set = sess_sub.add_parser("set", help="Set session key-value")
    ss_set.add_argument("--id", required=True, help="Session ID")
    ss_set.add_argument("--key", required=True, help="Key")
    ss_set.add_argument("--value", required=True, help="Value")
    ss_del = sess_sub.add_parser("delete", help="Delete session")
    ss_del.add_argument("--id", required=True, help="Session ID")
    p_sess.set_defaults(func=cmd_session)

    # 7. Metrics & KPI dashboard
    p_metrics = subparsers.add_parser("metrics", help="KPI dashboard (context, KV-cache, rollback, verification, retry ceiling)")
    p_metrics.add_argument("--json", action="store_true", help="Machine-readable JSON output")
    p_metrics.add_argument("--by-tool", action="store_true", help="Per-tool MCP telemetry breakdown (v0.5)")
    p_metrics.add_argument(
        "--context-pct", type=int, default=None, help="Override context usage %% (default: read from claude-progress.txt)"
    )
    p_metrics.set_defaults(func=cmd_metrics)

    # Tool-surface size for the metrics dashboard: the number of top-level subcommands.
    p_metrics.set_defaults(tool_surface=len(subparsers.choices))
    return parser


def main(argv: list[str] | None = None) -> int:
    # Điểm vào CLI: không có tham số thì chạy wizard thiết lập lần đầu (nếu interactive) rồi in help
    utf8_stdio()
    effective_args = sys.argv[1:] if argv is None else list(argv)
    if not effective_args:
        # Bare root invocation: check if interactive first-time setup is needed
        wizard = OnboardingWizard()
        if wizard.is_interactive() and wizard.is_needed():
            success = wizard.run()
            return 0 if success else 1
        parser = build_parser()
        parser.print_help()
        return 0

    # Parse tham số và gọi hàm xử lý tương ứng (đã gắn qua set_defaults)
    parser = build_parser()
    args = parser.parse_args(argv)
    if hasattr(args, "func"):
        rc: int = args.func(args)
        return rc
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
