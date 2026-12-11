"""Memory and skill commands."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.semantic import SemanticMemory
from agent_system.skills.registry import SkillRegistry


def cmd_memory(args: argparse.Namespace) -> int:
    # Các thao tác với bộ nhớ: index tài liệu, tìm kiếm ngữ nghĩa (BM25), ghi/đọc recovery recipe
    """Memory operations (semantic search, indexing, recovery recipes)."""
    if args.memory_action == "index":
        # Lưu tài liệu vào bộ nhớ ngữ nghĩa theo category để tìm kiếm về sau
        mem = SemanticMemory()
        mem.index_document(args.id, args.content, category=args.category)
        sys.stdout.write(f"Indexed document '{args.id}' into category '{args.category}'.\n")
        return 0

    elif args.memory_action == "search":
        # Tìm kiếm BM25 trong bộ nhớ ngữ nghĩa, trả top_k kết quả liên quan nhất
        mem = SemanticMemory()
        results = mem.search(args.query, category=args.category, top_k=args.top_k, expand_parents=args.expand_parents)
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
