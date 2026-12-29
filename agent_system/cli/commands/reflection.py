"""Critic and reflect commands."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agent_system.cli.commands.common import _read_input
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.semantic import SemanticMemory, checkout_of, resolve_db_path
from agent_system.reflection.adapters.config_rules import (
    MarkdownRulesCritic,
    PluginManifestCritic,
)
from agent_system.reflection.adapters.python_ast import PythonAstCritic
from agent_system.reflection.critic import CriticEngine, SchemaCritic
from agent_system.reflection.llm_patcher import default_patcher
from agent_system.reflection.reflector import SelfReflector
from agent_system.storage.sqlite_store import SQLiteStore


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
    # Reuse one store for semantic + episodic memory (same DB as other CLI memory cmds)
    store = SQLiteStore(resolve_db_path(Path.cwd()))
    # Reflector điều phối vòng lặp: đánh giá -> vá -> đánh giá lại cho tới khi pass hoặc hết vòng;
    # semantic/episodic được nối vào để tự ghi insight + auto-recipe khi vá thành công
    reflector = SelfReflector(
        engine,
        custom_patcher=default_patcher(),
        max_iterations=args.max_iterations,
        semantic=SemanticMemory(store=store),
        episodic=EpisodicMemory(store=store, checkout=checkout_of(Path.cwd())),
        task_id=args.task_id,
        issue_key=args.issue_key,
        checkout=checkout_of(Path.cwd()),
    )

    res = reflector.reflect_and_patch(content, context={"language": "python"})

    # --output-code: in thẳng code đã vá; ngược lại in báo cáo JSON
    if res.llm_patched:
        sys.stderr.write("LLM-patched output: review before use\n")
    if args.output_code:
        sys.stdout.write(res.final_artifact + "\n")
    else:
        output = {
            "success": res.success,
            "iterations": res.iterations,
            "patched": res.patched,
            "message": res.message,
            "final_artifact": res.final_artifact,
            "llm_patched": res.llm_patched,
            "requires_review": res.requires_review,
        }
        sys.stdout.write(json.dumps(output, indent=2, ensure_ascii=False) + "\n")

    return 0 if res.success else 1
