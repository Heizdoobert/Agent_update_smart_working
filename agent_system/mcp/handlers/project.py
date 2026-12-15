"""Codebase scan and brownfield init tool handlers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent_system.core.paths import is_within_roots
from agent_system.mcp.handlers.base import HandlerBase
from agent_system.sdk.ingestion import KnowledgeIngester
from agent_system.sdk.scanner import CodebaseScanner


class ProjectHandlers(HandlerBase):
    """Handlers for agent_scan and agent_init_auto tools."""

    def _tool_agent_scan(self, args: dict[str, Any]) -> str:
        root = args.get("root") or str(self.root_path)
        scanner = CodebaseScanner(root_path=root)
        manifest = scanner.scan()
        return json.dumps(manifest.to_dict(), indent=2)

    def _tool_agent_init_auto(self, args: dict[str, Any]) -> str:
        root = args.get("root") or str(self.root_path)
        # Same containment rule as PluginRegistry (resolve() first, so ../ and symlink escapes are refused).
        if not is_within_roots(Path(root), [self.root_path]):
            raise PermissionError(
                f"Security violation: path '{Path(root).resolve()}' is outside whitelisted directories: [{self.root_path}]"
            )
        scanner = CodebaseScanner(root_path=root)
        manifest = scanner.scan()
        ingester = KnowledgeIngester(root_path=root)
        res = ingester.ingest(manifest)
        return json.dumps(
            {
                "status": "SUCCESS",
                "rules_path": str(res.rules_path),
                "rules_bytes": res.rules_bytes,
                "chunks_indexed": res.chunks_indexed,
                "documents_failed": res.documents_failed,
                "manifest": manifest.to_dict(),
            },
            indent=2,
        )
