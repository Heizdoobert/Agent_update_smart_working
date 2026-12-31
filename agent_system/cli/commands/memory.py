"""Memory and skill commands."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from agent_system.core.truncator import ContextBudget, _fit, _json_bytes, sandwich
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.graph import rebuild_graph
from agent_system.memory.inbox import INBOX_DB, inbox_add, inbox_import
from agent_system.memory.learn_gate import LearnRejected
from agent_system.memory.review import cmd_review
from agent_system.memory.semantic import SemanticMemory, checkout_key, checkout_of, git_toplevel, resolve_db_path
from agent_system.sdk import librarian
from agent_system.skills.registry import SkillRegistry
from agent_system.storage.sqlite_store import SQLiteStore


def _capped(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fit retrieved items under the retrieval caps as they are written: JSON indented by 2, plus a newline."""
    # What indentation and the ",\n" add to each item; it depends on the keys, not on the texts that get cut.
    pads = [len(json.dumps([i], indent=2, ensure_ascii=False).encode("utf-8")) - _json_bytes(i) - 2 for i in items]
    return _fit(
        items,
        ContextBudget.RETRIEVAL_PAYLOAD_BYTES - sum(pads) - 3,  # 3: outer brackets and newline
        ContextBudget.RETRIEVAL_ITEM_BYTES - max(pads, default=0),
    )


def _readable(item: dict[str, Any], full: dict[str, Any]) -> bool:
    """Whether a capped item still shows some content under its whole id."""
    # an id of half the item cap or more can never stay whole: do not drop ranks for it
    if item.get("id") != full["id"] and _json_bytes(full["id"]) < ContextBudget.RETRIEVAL_ITEM_BYTES // 2:
        return False
    content, original = item.get("content", ""), full["content"]
    return content == original or bool(content.removesuffix("\n... [TRUNCATED]")) and content.endswith("[TRUNCATED]")


def cmd_memory(args: argparse.Namespace) -> int:
    # Các thao tác với bộ nhớ: index tài liệu, tìm kiếm ngữ nghĩa (BM25), ghi/đọc recovery recipe
    """Memory operations (semantic search, indexing, recovery recipes)."""
    # Inbox actions are dispatched before any SemanticMemory()/SQLiteStore(): they touch only inbox.db
    if args.memory_action == "inbox-add":
        db = Path(args.db) if args.db else INBOX_DB
        try:
            sha = inbox_add(args.text, args.source, db)
        except (LearnRejected, OSError) as exc:
            sys.stderr.write(f"error: {exc}\n")
            return 1
        sys.stdout.write(sha + "\n")
        return 0

    if args.memory_action == "inbox-import":
        db = Path(args.db) if args.db else INBOX_DB
        try:
            accepted, errors = inbox_import(Path(args.file), db)
        except OSError as exc:
            sys.stderr.write(f"error: {exc}\n")
            return 1
        for err in errors:
            sys.stderr.write(f"skipped {err}\n")
        sys.stdout.write(f"Imported {accepted} line(s), skipped {len(errors)}.\n")
        return 1 if errors else 0

    if args.memory_action == "review":
        return cmd_review(args)

    if args.memory_action == "index":
        # Lưu tài liệu vào bộ nhớ ngữ nghĩa theo category để tìm kiếm về sau; gắn checkout (git root của --root)
        mem = SemanticMemory(store=SQLiteStore(resolve_db_path(args.root)))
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
        mem = SemanticMemory(store=SQLiteStore(resolve_db_path(args.root)))
        top = None if args.all else git_toplevel(args.root)
        checkout = checkout_key(top) if top else None
        results = mem.search(
            args.query,
            category=args.category,
            top_k=min(args.top_k, sys.maxsize),  # SQLite LIMIT takes 64 bits at most
            expand_parents=args.expand_parents,
            checkout=checkout,
            include_untagged=True,  # pre-checkout rows have no owner; keep them visible, noted below
            max_bytes=sys.maxsize,  # no cut in search: it would drop low ranks; cut below instead
            deep=args.deep,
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
        kept = len(output)
        # Leave out the lowest ranks only while some item cannot keep its id and some content under the payload cap
        while True:
            ranked = sandwich(output[:kept])
            capped = _capped(ranked)
            if kept <= 1 or all(_readable(c, o) for c, o in zip(capped, ranked, strict=True)):
                break
            kept -= 1
        if kept < len(output):
            sys.stderr.write(f"note: {len(output) - kept} lowest-ranked result(s) left out: they do not fit the payload cap.\n")
        sys.stdout.write(json.dumps(capped, indent=2, ensure_ascii=False) + "\n")
        return 0

    elif args.memory_action == "rebuild-graph":
        # Dựng lại cạnh tương đồng từ embedding đã lưu; đồ thị rỗng dù đủ node là lỗi, không được im lặng
        try:
            nodes, edges, untagged, linkable = rebuild_graph(SQLiteStore(resolve_db_path(args.root)))
        except ImportError:
            sys.stderr.write("error: rebuild-graph needs numpy (installed with fastembed).\n")
            return 1
        if untagged:
            sys.stderr.write(f"note: skipped {untagged} untagged memory item(s); re-index them with --root to link them.\n")
        if not edges:
            if linkable:
                sys.stderr.write(f"error: 0 edges from {nodes} node(s): no pair is similar enough; the graph is empty.\n")
                return 1
            sys.stderr.write("warning: 0 edges: no checkout has 2 or more items with embeddings.\n")
        sys.stdout.write(f"Rebuilt graph: {nodes} node(s), {edges} edge(s).\n")
        return 0

    elif args.memory_action == "map":
        # Exit 0 also for "no git", "locked" and a failed model call: the reason is in "note"
        sys.stdout.write(json.dumps(librarian.run(args.root), ensure_ascii=False) + "\n")
        return 0

    elif args.memory_action == "recipe-record":
        # Lưu recipe khắc phục lỗi (key -> cách sửa) vào bộ nhớ tình huống
        episodic = EpisodicMemory(store=SQLiteStore(resolve_db_path(args.root)), checkout=checkout_of(args.root))
        episodic.record_recipe(args.key, args.recipe)
        sys.stdout.write(f"Recorded recovery recipe for '{args.key}'.\n")
        return 0

    elif args.memory_action == "recipe-get":
        # Tra recipe đã lưu theo key; trả lỗi nếu chưa có
        store = SQLiteStore(resolve_db_path(args.root))
        episodic = EpisodicMemory(store=store, checkout=checkout_of(args.root), any_checkout=git_toplevel(args.root) is None)
        rec = episodic.lookup_recipe(args.key)
        if not rec:
            sys.stderr.write(f"No recipe found for '{args.key}'.\n")
            return 1
        sys.stdout.write(json.dumps(_capped([dict(rec)])[0], indent=2, ensure_ascii=False) + "\n")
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
