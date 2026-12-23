"""Project scan, init, install and MCP server commands."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agent_system.mcp.server import MCPServer
from agent_system.sdk.ingestion import KnowledgeIngester
from agent_system.sdk.scanner import MAX_DOC_FILES, CodebaseScanner
from agent_system.sdk.wizard import OnboardingWizard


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
                "documents_failed": result.documents_failed,
                "manifest": manifest.to_dict(),
            }
            sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        else:
            extra = []
            if result.memory_only:
                extra.append("- Memory-only mode (no AGENTS.md / agent_plugin.json written)")
            if result.files_skipped:
                extra.append(f"- Incremental: {result.files_skipped} unchanged doc(s) skipped")
            if result.documents_failed:
                extra.append(f"- WARNING: {result.documents_failed} doc(s) failed to index; previous index kept, retried next run")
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


def cmd_install(args: argparse.Namespace) -> int:
    """Install Universal System Instructions and MCP configurations into AI clients."""
    from agent_system.sdk.installer import (
        UNIVERSAL_SYSTEM_INSTRUCTION,
        ConfigParseError,
        install_agent_environment,
        install_claude_hooks,
    )

    if args.print_instruction:
        sys.stdout.write(UNIVERSAL_SYSTEM_INSTRUCTION)
        return 0

    if args.target == "hooks":
        if args.dry_run or args.json:
            sys.stderr.write("--target hooks takes neither --dry-run nor --json\n")
            return 2
        try:
            changed = install_claude_hooks()
        except (ConfigParseError, OSError) as exc:
            sys.stderr.write(f"FAILED: {exc}\n")
            return 1
        sys.stdout.write("Claude Code hooks " + ("added\n" if changed else "already present\n"))
        return 0

    results = install_agent_environment(target=args.target, dry_run=args.dry_run)
    failed = sum(1 for item in [*results["mcp_installed"], *results["rules_installed"]] if item["status"].startswith("FAILED"))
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
        if failed:
            sys.stdout.write(f"\nInstallation finished with errors: {failed} target(s) failed.\n")
        else:
            sys.stdout.write("\nInstallation complete. Restart your AI client (Claude Desktop / Cursor) to activate.\n")
    return 1 if failed else 0


def cmd_mcp(args: argparse.Namespace) -> int:
    """Start Model Context Protocol (MCP) JSON-RPC 2.0 stdio server."""
    server = MCPServer(root_path=args.root or ".")
    server.run_stdio()
    return 0
