"""Unified CLI Toolkit for Agent System (agent-system)."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from agent_system import __version__
from agent_system.core.session import SessionManager
from agent_system.mcp.server import MCPServer
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.semantic import SemanticMemory, checkout_key, checkout_of, git_toplevel
from agent_system.metrics import (
    FLOW_RETRY_CEILING,
    FLOW_RETRY_CEILING_SINGLE,
    Metric,
    compute_runtime_metrics,
    context_usage_pct,
    flow_should_handoff,
    get_default_telemetry,
    input_output_ratio,
    kv_cache_hit_rate,
    rollback_rate,
    self_verification_rate,
    token_shift_to_verification,
    tool_count,
)
from agent_system.reasoning.astar import AStarPlanner
from agent_system.reasoning.mcts import MCTSPlanner
from agent_system.reasoning.transition import (
    ActionDefinition,
    StateMachineTransitionModel,
    StateNode,
)
from agent_system.reflection.adapters.config_rules import (
    MarkdownRulesCritic,
    PluginManifestCritic,
)
from agent_system.reflection.adapters.python_ast import PythonAstCritic
from agent_system.reflection.critic import CriticEngine, SchemaCritic
from agent_system.reflection.llm_patcher import default_patcher
from agent_system.reflection.reflector import SelfReflector
from agent_system.sdk.ingestion import KnowledgeIngester
from agent_system.sdk.registry import PluginRegistry
from agent_system.sdk.scanner import MAX_DOC_FILES, CodebaseScanner
from agent_system.sdk.wizard import OnboardingWizard
from agent_system.skills.registry import SkillRegistry
from agent_system.storage.sqlite_store import SQLiteStore


def _read_input(file_arg: str | None = None) -> str:
    # Đọc input từ: chuỗi JSON inline, đường dẫn file, hoặc stdin (nếu là '-' hoặc pipe)
    """Read input from inline JSON string, file path, or stdin if '-' or piped."""
    if not file_arg:
        # Không truyền tham số: nếu stdin có dữ liệu pipe vào thì đọc, ngược lại trả chuỗi rỗng
        if not sys.stdin.isatty():
            return sys.stdin.read()
        return ""

    stripped = file_arg.strip()
    # Nếu chuỗi bắt đầu bằng { hoặc [ thì coi như JSON inline, trả về nguyên văn
    if (stripped.startswith("{") and stripped.endswith("}")) or (stripped.startswith("[") and stripped.endswith("]")):
        return file_arg

    # Ngược lại coi là đường dẫn file
    if file_arg != "-":
        try:
            p = Path(file_arg)
            if p.is_file():
                return p.read_text(encoding="utf-8")
        except OSError:
            pass
        sys.stderr.write(f"Error: File '{file_arg}' not found.\n")
        sys.exit(1)

    # file_arg == '-' hoặc stdin có dữ liệu pipe: đọc từ stdin
    if not sys.stdin.isatty() or file_arg == "-":
        return sys.stdin.read()

    return ""


def cmd_plan(args: argparse.Namespace) -> int:
    # Lập kế hoạch bằng A* hoặc MCTS từ mô hình trạng thái + tập action
    """Execute A* or MCTS planning from state model."""
    initial_raw = _read_input(args.initial)
    if not initial_raw:
        sys.stderr.write("Error: Missing initial state JSON (--initial or stdin).\n")
        return 1

    # Parse trạng thái ban đầu thành StateNode
    init_dict = json.loads(initial_raw)
    initial_state = StateNode(state_id="init", attributes=init_dict)

    # Gom tập action: từ --actions hoặc từ plugin của project hiện tại
    action_defs: list[ActionDefinition] = []
    if args.actions:
        actions_raw = _read_input(args.actions)
        if not actions_raw:
            sys.stderr.write("Error: Missing actions JSON (--actions).\n")
            return 1

        actions_data = json.loads(actions_raw)
        action_defs = [
            ActionDefinition(
                name=a["name"],
                cost=a.get("cost", 1.0),
                preconditions=a.get("preconditions", {}),
                effects=a.get("effects", {}),
            )
            for a in actions_data
        ]
    else:
        # Fallback: lấy action từ plugin nếu project có đăng ký
        try:
            registry = PluginRegistry(allowed_roots=[Path.cwd()])
            plugin = registry.load_plugin(Path.cwd())
            if plugin:
                action_defs = registry.get_all_actions()
        except Exception as e:
            sys.stderr.write(f"Warning: Failed to load plugin actions: {e}\n")

    if not action_defs:
        sys.stderr.write("Error: No action definitions found via --actions or project plugin.\n")
        return 1

    # Xây mô hình chuyển trạng thái từ tập action
    model = StateMachineTransitionModel(action_defs)
    goal_key = args.goal_key
    goal_val: Any = True
    # goal-value có thể là JSON (số, bool, object) hoặc chuỗi thường
    if args.goal_value is not None:
        try:
            goal_val = json.loads(args.goal_value)
        except json.JSONDecodeError, TypeError:
            goal_val = args.goal_value

    # Hàm kiểm tra trạng thái đã đạt goal chưa
    def is_goal(state: StateNode) -> bool:
        val = state.get(goal_key)
        return bool(val == goal_val)

    # Chọn thuật toán: MCTS (mô phỏng ngẫu nhiên) hoặc A* (tìm đường tối ưu)
    # Priors kinh nghiệm từ Semantic/Episodic memory (batch 1 lần trước vòng lặp search)
    from agent_system.reasoning.priors import MemoryPriorEstimator, PriorEstimationResult

    priors: PriorEstimationResult = PriorEstimationResult()
    if not args.no_memory_priors:
        try:
            estimator = MemoryPriorEstimator(
                semantic_memory=SemanticMemory(store=None),
                episodic_memory=EpisodicMemory(store=None),
            )
            priors = estimator.estimate(action_defs, goal_context=goal_key)
        except Exception:
            priors = PriorEstimationResult()  # storage lỗi -> planner thuần túy

    if priors.warnings:
        for w in priors.warnings:
            sys.stderr.write(f"Memory warning for action '{w['action']}': {w['recipe']}\n")

    planner: AStarPlanner | MCTSPlanner
    if args.method == "mcts":
        planner = MCTSPlanner(
            model,
            max_rollout_depth=args.max_depth,
            action_priors=priors.action_bonuses or None,
        )
        plan = planner.plan(initial_state, is_goal, simulations=args.simulations)
    else:
        planner = AStarPlanner(model, cost_multipliers=priors.cost_multipliers or None)
        plan = planner.plan(initial_state, is_goal)

    if not plan:
        sys.stderr.write("Planning failed: No valid path found to goal.\n")
        return 1

    # In kết quả dạng JSON: các bước cần thực hiện để đạt goal
    output: dict[str, Any] = {
        "plan_id": plan.plan_id,
        "goal_id": plan.goal_id,
        "score": plan.total_score,
        "rationale": plan.rationale,
        "steps": [{"step": s.step_id, "action": s.action_type, "params": s.parameters} for s in plan.steps],
    }
    if priors.warnings:
        output["memory_warnings"] = priors.warnings
    sys.stdout.write(json.dumps(output, indent=2, ensure_ascii=False) + "\n")
    return 0


def cmd_critic(args: argparse.Namespace) -> int:
    # Đánh giá artifact (code/JSON/markdown/manifest) qua các critic đã đăng ký
    """Evaluate an artifact through registered critics."""
    content = _read_input(args.file)
    if not content:
        sys.stderr.write("Error: No artifact content provided to evaluate.\n")
        return 1

    # Tự động nhận diện ngôn ngữ từ phần mở rộng file hoặc nội dung, trừ khi user chỉ định --language
    lang = getattr(args, "language", "auto")
    if lang == "auto":
        fname = (args.file or "").lower()
        if fname.endswith((".md", ".markdown")):
            lang = "markdown"
        elif fname.endswith("agent_plugin.json") or fname.endswith("manifest.json"):
            lang = "manifest"
        elif fname.endswith(".json"):
            lang = "json"
        elif fname.endswith(".py"):
            lang = "python"
        elif content.strip().startswith("# "):
            lang = "markdown"
        elif content.strip().startswith("{") and ("rules_path" in content or "entrypoint" in content):
            lang = "manifest"
        elif content.strip().startswith("{") or content.strip().startswith("["):
            lang = "json"
        else:
            lang = "python"

    # Chọn critic phù hợp với ngôn ngữ đã nhận diện
    engine = CriticEngine()
    if lang == "python":
        engine.register_critic(PythonAstCritic(require_type_annotations=args.strict))
    elif lang == "markdown":
        engine.register_critic(MarkdownRulesCritic())
    elif lang == "manifest":
        engine.register_critic(PluginManifestCritic())
    elif lang == "json":
        engine.register_critic(SchemaCritic())
    else:
        engine.register_critic(PythonAstCritic())

    # Chạy đánh giá và in kết quả JSON: verdict (pass/reject), điểm, diagnostics kèm fix gợi ý
    report = engine.evaluate(content, context={"language": lang})

    output = {
        "status": report.verdict.status.value,
        "score": report.verdict.score,
        "summary": report.verdict.summary,
        "diagnostics": [
            {
                "code": d.code,
                "message": d.message,
                "severity": d.severity,
                "line": d.line,
                "fix": d.fix_recipe,
            }
            for d in report.diagnostics
        ],
        "suggestions": report.suggestions,
    }
    sys.stdout.write(json.dumps(output, indent=2, ensure_ascii=False) + "\n")
    return 0 if report.is_passed else 1


def cmd_reflect(args: argparse.Namespace) -> int:
    # Tự phản chiếu và tự vá code: chạy critic, nếu fail thì vá và lặp lại tối đa max_iterations lần
    """Execute in-memory self-reflection and auto-repair."""
    content = _read_input(args.file)
    if not content:
        sys.stderr.write("Error: No artifact provided to reflect and patch.\n")
        return 1

    # Critic kiểm tra code Python (bật strict nếu user yêu cầu bắt buộc type annotation)
    engine = CriticEngine([PythonAstCritic(require_type_annotations=args.strict)])
    # Reuse one default store for semantic + episodic memory (same DB as other CLI memory cmds)
    store = SQLiteStore()
    # Reflector điều phối vòng lặp: đánh giá -> vá -> đánh giá lại cho tới khi pass hoặc hết vòng;
    # semantic/episodic được nối vào để tự ghi insight + auto-recipe khi vá thành công
    reflector = SelfReflector(
        engine,
        custom_patcher=default_patcher(),
        max_iterations=args.max_iterations,
        semantic=SemanticMemory(store=store),
        episodic=EpisodicMemory(store=store),
        task_id=args.task_id,
        issue_key=args.issue_key,
        checkout=checkout_of(Path.cwd()),
    )

    res = reflector.reflect_and_patch(content, context={"language": "python"})

    # --output-code: in thẳng code đã vá; ngược lại in báo cáo JSON
    if args.output_code:
        sys.stdout.write(res.final_artifact + "\n")
    else:
        output = {
            "success": res.success,
            "iterations": res.iterations,
            "patched": res.patched,
            "message": res.message,
            "final_artifact": res.final_artifact,
        }
        sys.stdout.write(json.dumps(output, indent=2, ensure_ascii=False) + "\n")

    return 0 if res.success else 1


def cmd_memory(args: argparse.Namespace) -> int:
    # Các thao tác với bộ nhớ: index tài liệu, tìm kiếm ngữ nghĩa (BM25), ghi/đọc recovery recipe
    """Memory operations (semantic search, indexing, recovery recipes)."""
    if args.memory_action == "index":
        # Lưu tài liệu vào bộ nhớ ngữ nghĩa theo category để tìm kiếm về sau; gắn checkout (git root của --root)
        mem = SemanticMemory()
        try:
            mem.index_document(args.id, args.content, category=args.category, metadata={"checkout": checkout_of(args.root)})
        except ValueError as exc:
            sys.stderr.write(f"error: {exc}\n")
            return 1
        sys.stdout.write(f"Indexed document '{args.id}' into category '{args.category}'.\n")
        return 0

    elif args.memory_action == "search":
        # Tìm kiếm BM25 trong bộ nhớ ngữ nghĩa, trả top_k kết quả liên quan nhất
        # Mặc định chỉ tìm trong checkout git của --root (cwd); --all tìm mọi checkout; ngoài git thì không lọc
        mem = SemanticMemory()
        top = None if args.all else git_toplevel(args.root)
        checkout = checkout_key(top) if top else None
        results = mem.search(
            args.query,
            category=args.category,
            top_k=args.top_k,
            expand_parents=args.expand_parents,
            checkout=checkout,
            include_untagged=True,  # pre-checkout rows have no owner; keep them visible, noted below
        )
        if checkout is not None:
            # Mục cũ chưa có thẻ checkout được giữ lại (không mất) nhưng không thuộc checkout nào: báo trên stderr
            with mem.store.transaction() as cur:
                sql = "SELECT COUNT(*) FROM memories WHERE json_extract(metadata_json, '$.checkout') IS NULL"
                params: list[str] = []
                if args.category:
                    sql += " AND category = ?"
                    params.append(args.category)
                untagged = cur.execute(sql, params).fetchone()[0]
            if untagged:
                sys.stderr.write(
                    f"note: {untagged} memory item(s) have no checkout tag, so they are included from every checkout; "
                    "re-index them with --root to scope them.\n"
                )
        output = [
            {
                "id": r.item_id,
                "category": r.category,
                "score": r.score,
                "content": r.content,
            }
            for r in results
        ]
        sys.stdout.write(json.dumps(output, indent=2, ensure_ascii=False) + "\n")
        return 0

    elif args.memory_action == "recipe-record":
        # Lưu recipe khắc phục lỗi (key -> cách sửa) vào bộ nhớ tình huống
        episodic = EpisodicMemory()
        episodic.record_recipe(args.key, args.recipe)
        sys.stdout.write(f"Recorded recovery recipe for '{args.key}'.\n")
        return 0

    elif args.memory_action == "recipe-get":
        # Tra recipe đã lưu theo key; trả lỗi nếu chưa có
        episodic = EpisodicMemory()
        rec = episodic.lookup_recipe(args.key)
        if not rec:
            sys.stderr.write(f"No recipe found for '{args.key}'.\n")
            return 1
        sys.stdout.write(json.dumps(rec, indent=2, ensure_ascii=False) + "\n")
        return 0

    sys.stderr.write("Unknown memory action.\n")
    return 1


def cmd_skill(args: argparse.Namespace) -> int:
    # Quản lý skill động: list / get / inject (đưa nội dung skill vào context của agent)
    """Dynamic skill management commands."""
    # Chỉ cho phép đọc skill trong thư mục được phép (chống path traversal)
    allowed_dir = Path(args.root_dir).resolve() if args.root_dir else Path.cwd()
    registry = SkillRegistry(allowed_roots=[allowed_dir])
    registry.scan_directory(allowed_dir)

    if args.skill_action == "list":
        # Liệt kê toàn bộ skill đã scan được
        skills = registry.list_skills()
        sys.stdout.write(json.dumps(skills, indent=2) + "\n")
        return 0

    elif args.skill_action == "get":
        skill = registry.get_skill(args.name)
        if not skill:
            sys.stderr.write(f"Skill '{args.name}' not found.\n")
            return 1
        out = {
            "name": skill.name,
            "description": skill.description,
            "instructions": skill.instructions,
            "path": skill.path,
            "sha256": skill.sha256,
        }
        sys.stdout.write(json.dumps(out, indent=2, ensure_ascii=False) + "\n")
        return 0

    elif args.skill_action == "inject":
        # Ghép nội dung nhiều skill (phân cách bởi dấu phẩy) thành context, giới hạn max_bytes
        names = [s.strip() for s in args.names.split(",") if s.strip()]
        ctx = registry.build_skill_context(names, max_bytes=args.max_bytes)
        sys.stdout.write(ctx + "\n")
        return 0

    sys.stderr.write("Unknown skill action.\n")
    return 1


def cmd_session(args: argparse.Namespace) -> int:
    # Quản lý session: list / get / set / delete — lưu trạng thái giữa các lần chạy CLI
    """Session state inspection and manipulation."""
    mgr = SessionManager()

    if args.session_action == "list":
        sessions = mgr.list_sessions()
        sys.stdout.write(json.dumps(sessions, indent=2) + "\n")
        return 0

    elif args.session_action == "get":
        sess = mgr.get_session(args.id)
        if not sess:
            sys.stderr.write(f"Session '{args.id}' not found.\n")
            return 1
        sys.stdout.write(json.dumps(sess.data, indent=2, ensure_ascii=False) + "\n")
        return 0

    elif args.session_action == "set":
        sess = mgr.get_or_create(args.id)
        sess.set(args.key, args.value)
        mgr.save_session(sess)
        sys.stdout.write(f"Updated session '{args.id}': {args.key} = {args.value}\n")
        return 0

    elif args.session_action == "delete":
        deleted = mgr.delete_session(args.id)
        sys.stdout.write(f"Deleted session '{args.id}': {deleted}\n")
        return 0

    sys.stderr.write("Unknown session action.\n")
    return 1


def cmd_scan(args: argparse.Namespace) -> int:
    # Quét codebase, trích xuất manifest: ngôn ngữ, tech stack, test framework, build commands, rules
    """Scan codebase and output structured manifest."""
    root_path = Path(args.root or ".").resolve()
    scanner = CodebaseScanner(root_path=root_path)
    manifest = scanner.scan()

    if args.json:
        sys.stdout.write(json.dumps(manifest.to_dict(), indent=2) + "\n")
        return 0

    lines = [
        "=== Project Scan Summary ===",
        f"Root Path:        {manifest.root_path}",
        f"Primary Language: {manifest.primary_language}",
        f"Tech Stack:       {', '.join(manifest.tech_stack) if manifest.tech_stack else 'None'}",
        f"Test Framework:   {manifest.test_framework or 'Not detected'}",
        f"Manifest Files:   {', '.join(manifest.extra_metadata.get('manifest_files', [])) or 'None'}",
        f"Docs Found:       {len(manifest.documentation_files)} files ({', '.join(manifest.documentation_files[:5])})",
        f"Rules Extracted:  {len(manifest.detected_rules)} conventions",
    ]
    if manifest.build_commands:
        lines.append("Build Commands:")
        for k, v in manifest.build_commands.items():
            lines.append(f"  - {k}: {v}")
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    # Khởi tạo cấu hình SDK cho project: tương tác hoặc tự động (--auto) bằng cách scan codebase
    """Bootstrap project SDK configuration interactively or via auto-scan."""
    root_dir = args.root or args.target_dir or "."
    if args.auto or getattr(args, "memory_only", False):
        # Chế độ tự động: scan codebase rồi ingest toàn bộ vào SDK, không hỏi
        # v0.5.1: --force (bypass incremental skip) + --memory-only (skip Tier-1 files)
        scanner = CodebaseScanner(root_path=root_dir)
        manifest = scanner.scan()
        ingester = KnowledgeIngester(
            root_path=root_dir,
            force=getattr(args, "force", False),
            memory_only=getattr(args, "memory_only", False),
        )
        result = ingester.ingest(manifest)
        if args.json:
            payload = {
                "status": "SUCCESS",
                "rules_path": None if result.memory_only else str(result.rules_path),
                "rules_bytes": result.rules_bytes,
                "chunks_indexed": result.chunks_indexed,
                # v0.5.1 incremental-bootstrap fields (back-compat: all defaults present)
                "memory_only": result.memory_only,
                "files_skipped": result.files_skipped,
                "chunks_skipped": result.chunks_skipped,
                "manifest": manifest.to_dict(),
            }
            sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        else:
            extra = []
            if result.memory_only:
                extra.append("- Memory-only mode (no AGENTS.md / agent_plugin.json written)")
            if result.files_skipped:
                extra.append(f"- Incremental: {result.files_skipped} unchanged doc(s) skipped")
            if manifest.extra_metadata.get("docs_truncated"):
                extra.append(
                    f"- WARNING: documentation truncated to {MAX_DOC_FILES} markdown files"
                )
            lines = [
                f"Successfully initialized project in '{root_dir}':",
                *([] if result.memory_only else [f"- Tier 1 Rules: {result.rules_path} ({result.rules_bytes} bytes)"]),
                f"- Tier 2 Memory: {result.chunks_indexed} doc sections indexed",
            ]
            lines.extend(extra)
            sys.stdout.write("\n".join(lines) + "\n")
        return 0

    wizard = OnboardingWizard(target_dir=root_dir)
    success = wizard.run()
    return 0 if success else 1


def cmd_mcp(args: argparse.Namespace) -> int:
    """Start Model Context Protocol (MCP) JSON-RPC 2.0 stdio server."""
    server = MCPServer(root_path=args.root or ".")
    server.run_stdio()
    return 0


def cmd_install(args: argparse.Namespace) -> int:
    """Install Universal System Instructions and MCP configurations into AI clients."""
    from agent_system.sdk.installer import (
        UNIVERSAL_SYSTEM_INSTRUCTION,
        install_agent_environment,
    )

    if args.print_instruction:
        sys.stdout.write(UNIVERSAL_SYSTEM_INSTRUCTION)
        return 0

    results = install_agent_environment(target=args.target, dry_run=args.dry_run)
    if args.json:
        sys.stdout.write(json.dumps(results, indent=2, ensure_ascii=False) + "\n")
    else:
        status_prefix = "[DRY-RUN] " if args.dry_run else ""
        sys.stdout.write(f"{status_prefix}Agent Environment Installation Summary:\n")
        sys.stdout.write("\n1. Model Context Protocol (MCP) Servers:\n")
        for item in results["mcp_installed"]:
            sys.stdout.write(f"  - {item['client']}: {item['path']} ({item['status']})\n")
        sys.stdout.write("\n2. Global System Instructions & Rules:\n")
        for item in results["rules_installed"]:
            sys.stdout.write(f"  - {item['path']} [{item['bytes']} bytes] ({item['status']})\n")
        sys.stdout.write("\nInstallation complete. Restart your AI client (Claude Desktop / Cursor) to activate.\n")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    # Báo cáo sức khỏe hệ thống: memory DB, embeddings, MCP client, flow-task bridge
    # Exit code 1 nếu có check fail (dùng được trong CI/script)
    """Print a health report; exit 1 when a required check fails."""
    from agent_system import doctor

    report = doctor.run()
    # --json in JSON thuần; mặc định in bản render dễ đọc
    sys.stdout.write(json.dumps(report, indent=2) + "\n" if args.json else doctor.render(report))
    return 0 if report["ok"] else 1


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
        choices=["all", "agy", "antigravity", "claude", "cursor", "windsurf", "hermes", "opencode", "mcp", "rules"],
        default="all",
        help="Target client or component (default: all)",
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
    m_search.add_argument("--root", default=".", help="Search this checkout (default: cwd)")
    m_search.add_argument(
        "--all",
        action="store_true",
        help="Search every checkout. Outside a git repo nothing is filtered (all checkouts are searched).",
    )

    m_rec_set = mem_sub.add_parser("recipe-record", help="Record recovery recipe")
    m_rec_set.add_argument("--key", required=True, help="Error or issue key")
    m_rec_set.add_argument("--recipe", required=True, help="Recovery recipe description")

    m_rec_get = mem_sub.add_parser("recipe-get", help="Lookup recovery recipe")
    m_rec_get.add_argument("--key", required=True, help="Error or issue key")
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

    return parser


def cmd_metrics(args: argparse.Namespace) -> int:
    """Render the KPI dashboard (M3/M6). Computes from handoff files, never a server.

    Never crashes on missing data: metrics with no source report level='no_data'.
    """
    root = Path.cwd()

    def _read(p: Path) -> str | None:
        try:
            return p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    progress = _read(root / "claude-progress.txt")
    feats_raw = _read(root / "features.json")

    # context usage % — last "NN%" mentioned in progress (or --context override)
    ctx_tokens = ctx_window = None
    m = re.search(r"(\d{1,3})\s*%", progress or "")
    if m:
        pct = min(99, int(m.group(1)))
        ctx_tokens, ctx_window = pct, 100
    if getattr(args, "context_pct", None) is not None:
        ctx_tokens, ctx_window = min(99, args.context_pct), 100

    # self-verification from features.json (done / total)
    proven = total = None
    if feats_raw:
        try:
            feats = json.loads(feats_raw).get("features", [])
            if feats:
                total = len(feats)
                proven = sum(1 for f in feats if f.get("status") == "done")
        except json.JSONDecodeError, AttributeError:
            pass

    # rollback — no revert source configured yet => no_data (documented, not fabricated)
    dash = [
        context_usage_pct(ctx_tokens, ctx_window),
        kv_cache_hit_rate(None, None),
        input_output_ratio(None, None),
        tool_count(12),  # live CLI subcommand surface count
        rollback_rate(None, None),
        self_verification_rate(proven, total),
        token_shift_to_verification(None, None),
        Metric(
            name="flow_retry_ceiling",
            value=float(FLOW_RETRY_CEILING),
            level="safe",
            action=(
                f"parallel FLOW loop: {FLOW_RETRY_CEILING} fails -> Human Gate; single loop keeps {FLOW_RETRY_CEILING_SINGLE} (THIẾT §18.5)"
            ),
        ),
    ]

    # Runtime Telemetry (spec §1): surface the in-process collector alongside
    # the 8-metric dashboard. A CLI invocation is a different process than the
    # MCP server, so its own collector is typically empty -> 9 no_data rows.
    # That is honest (documented, not fabricated) and satisfies the spec's
    # "cmd_metrics có thể hiển thị thêm phần Runtime Telemetry".
    runtime = compute_runtime_metrics()

    # v0.5 --by-tool: per-tool MCP telemetry breakdown (from the in-process
    # collector of THIS process; empty {} in a fresh CLI invocation).
    if getattr(args, "by_tool", False):
        by_tool = get_default_telemetry().snapshot().get("by_tool", {})
        if args.json:
            sys.stdout.write(json.dumps(by_tool, indent=2, ensure_ascii=False) + "\n")
            return 0
        sys.stdout.write("=== Per-Tool Telemetry (v0.5) ===\n")
        if not by_tool:
            sys.stdout.write("  (no MCP dispatches recorded in this process)\n")
        for name in sorted(by_tool):
            t = by_tool[name]
            sys.stdout.write(f"  {name:<28} calls={t['calls']}  avg_bytes={t['avg_bytes']}  utilization_avg={t['utilization_avg']}\n")
        return 0

    if args.json:
        # Flat named array (dashboard + runtime telemetry); entries are
        # disambiguated by Metric.name, so positional consumers are unaffected
        # by the added Runtime Telemetry section required by spec §1.
        sys.stdout.write(json.dumps([d.to_dict() for d in dash + runtime], indent=2, ensure_ascii=False) + "\n")
        return 0

    def _print_metric(d: Metric) -> None:
        dd = d.to_dict()
        val = dd.get("value")
        val_s = "n/a" if val != val else (str(val))  # NaN -> n/a
        sys.stdout.write(f"  [{dd['level']:<8}] {dd['name']:<28} = {val_s}\n")
        sys.stdout.write(f"               action: {dd['action']}\n")

    # text table
    sys.stdout.write("=== Agent System — KPI Dashboard ===\n")
    for d in dash:
        _print_metric(d)
    sys.stdout.write("=== Runtime Telemetry (MCP in-process) ===\n")
    for d in runtime:
        _print_metric(d)
    sys.stdout.write("=== flow retry ceiling ===\n")
    sys.stdout.write(f"  parallel  FLOW loop: max {FLOW_RETRY_CEILING} failed rounds -> Human Gate\n")
    sys.stdout.write(f"  single-agent loop  : max {FLOW_RETRY_CEILING_SINGLE} failed rounds (reflect ceiling)\n")
    sys.stdout.write(f"  handoff after {FLOW_RETRY_CEILING} parallel fails? {flow_should_handoff(FLOW_RETRY_CEILING, parallel=True)}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    # Điểm vào CLI: không có tham số thì chạy wizard thiết lập lần đầu (nếu interactive) rồi in help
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
