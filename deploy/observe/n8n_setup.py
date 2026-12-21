#!/usr/bin/env python3
"""Idempotent n8n bring-up for agent observability (stdlib only, py3.11+).

Creates data tables agent_events / agent_roster, the httpHeaderAuth credential, the
"Agent events ingest" workflow (placeholders substituted) and publishes it.
Prints only ids, names and status; never the API key or the webhook secret.
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

CRED_NAME = "agent-events-webhook"
HEADER_NAME = "X-Agent-Events-Secret"
WF_NAME = "Agent events ingest"
WORKFLOW_FILE = Path(__file__).resolve().parent / "n8n" / "agent_events.workflow.json"
CFG_DIR = Path.home() / ".config" / "agent-events"

TABLES: dict[str, list[tuple[str, str]]] = {
    "agent_events": [
        ("event_id", "string"), ("ts", "date"), ("pool", "string"), ("host", "string"), ("user", "string"),
        ("uid", "number"), ("session_id", "string"), ("agent_id", "string"), ("agent_type", "string"),
        ("event", "string"), ("tool_name", "string"), ("tool_use_id", "string"), ("model", "string"),
        ("cwd", "string"), ("input", "string"), ("output", "string"), ("meta", "string"), ("truncated", "boolean"),
    ],
    "agent_roster": [
        ("agent_id", "string"), ("parent_id", "string"), ("session_id", "string"), ("pool", "string"),
        ("host", "string"), ("user", "string"), ("role", "string"), ("agent_type", "string"),
        ("model_tier", "string"), ("status", "string"), ("started_at", "date"), ("ended_at", "date"),
        ("last_action", "string"), ("tool_calls", "number"), ("updated_at", "date"),
    ],
}


class SetupError(Exception):
    """Runtime/API failure (exit 1)."""


class ConfigError(SetupError):
    """Bad credential file (exit 2)."""


def read_secret_file(path: Path) -> str:
    """Read a 0600, self-owned file; raise SetupError (exit 2) otherwise. Message never contains content."""
    try:
        st = path.stat()
    except OSError as exc:
        raise ConfigError(f"cannot stat {path}: {exc.strerror}") from exc
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o600:
        raise ConfigError(f"{path} must be a regular file, mode 0600, owned by uid {os.getuid()}")
    value = path.read_text(encoding="utf-8").strip()
    if not value:
        raise ConfigError(f"{path} is empty")
    return value


class Api:
    def __init__(self, base_url: str, api_key: str, redact: tuple[str, ...]) -> None:
        self.base = base_url.rstrip("/")
        self.key = api_key
        self.redact = redact

    def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("X-N8N-API-KEY", self.key)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            status, raw = exc.code, exc.read()
        except urllib.error.URLError as exc:
            raise SetupError(f"{method} {path}: {exc.reason}") from exc
        try:
            return status, json.loads(raw) if raw else None
        except ValueError:
            return status, None

    def ok(self, method: str, path: str, body: Any = None) -> Any:
        status, payload = self.call(method, path, body)
        if not 200 <= status < 300:
            msg = json.dumps(payload)[:200] if payload is not None else ""
            for secret in self.redact:
                msg = msg.replace(secret, "[REDACTED]")
            raise SetupError(f"{method} {path} -> HTTP {status} {msg}")
        return payload

    def list_all(self, path: str, extra: str = "") -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        cursor = ""
        while True:
            q = f"limit=250{extra}" + (f"&cursor={urllib.parse.quote(cursor)}" if cursor else "")
            page = self.ok("GET", f"{path}?{q}")
            out.extend(page.get("data") or [])
            cursor = page.get("nextCursor") or ""
            if not cursor:
                return out


def ensure_table(api: Api, name: str, columns: list[tuple[str, str]]) -> str:
    found = next((t for t in api.list_all("/api/v1/data-tables") if t.get("name") == name), None)
    if found is None:
        created = api.ok("POST", "/api/v1/data-tables", {"name": name, "columns": [{"name": n, "type": t} for n, t in columns]})
        print(f"table {name} id={created['id']} created")
        return str(created["id"])
    tid = str(found["id"])
    have = {c["name"] for c in (api.ok("GET", f"/api/v1/data-tables/{tid}").get("columns") or [])}
    missing = [(n, t) for n, t in columns if n not in have]
    for n, t in missing:
        status, _ = api.call("POST", f"/api/v1/data-tables/{tid}/columns", {"name": n, "type": t})
        print(f"table {name} id={tid} column {n} {'added' if 200 <= status < 300 else f'MISSING (HTTP {status})'}")
    if not missing:
        print(f"table {name} id={tid} exists")
    return tid


def load_ids(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_ids(path: Path, ids: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(ids, fh, indent=2)
    os.replace(tmp, path)


def ensure_credential(api: Api, secret: str, ids: dict[str, Any]) -> str:
    # n8n public API cannot list/read credentials, so the created id is remembered locally.
    if ids.get("credential_id"):
        print(f"credential {CRED_NAME} id={ids['credential_id']} exists (from n8n_ids.json)")
        return str(ids["credential_id"])
    body = {"name": CRED_NAME, "type": "httpHeaderAuth", "data": {"name": HEADER_NAME, "value": secret}}
    created = api.ok("POST", "/api/v1/credentials", body)
    print(f"credential {CRED_NAME} id={created['id']} created")
    return str(created["id"])


def render_workflow(template: str, cred_id: str, events_id: str, roster_id: str) -> dict[str, Any]:
    for ph, val in (("__CRED_ID__", cred_id), ("__EVENTS_TABLE_ID__", events_id), ("__ROSTER_TABLE_ID__", roster_id)):
        template = template.replace(ph, json.dumps(val)[1:-1])
    wf = json.loads(template)
    return {k: wf[k] for k in ("name", "nodes", "connections", "settings")}


def ensure_workflow(api: Api, wf: dict[str, Any]) -> str:
    found = next((w for w in api.list_all("/api/v1/workflows") if w.get("name") == WF_NAME), None)
    if found is None:
        wid = str(api.ok("POST", "/api/v1/workflows", wf)["id"])
        print(f"workflow {WF_NAME} id={wid} created")
    else:
        wid = str(found["id"])
        api.ok("PUT", f"/api/v1/workflows/{wid}", wf)
        print(f"workflow {WF_NAME} id={wid} updated")
    status, _ = api.call("POST", f"/api/v1/workflows/{wid}/publish", {})
    if status in (404, 405):
        status, _ = api.call("POST", f"/api/v1/workflows/{wid}/activate", {})
    if not 200 <= status < 300:
        raise SetupError(f"publish workflow {wid} -> HTTP {status}")
    print(f"workflow {wid} published")
    return wid


def query_roster(api: Api, n: int) -> list[dict[str, Any]]:
    tid = next((t["id"] for t in api.list_all("/api/v1/data-tables") if t.get("name") == "agent_roster"), None)
    if tid is None:
        raise SetupError("data table agent_roster not found")
    rows = api.list_all(f"/api/v1/data-tables/{tid}/rows")
    rows.sort(key=lambda r: str(r.get("updated_at") or ""), reverse=True)
    return rows[:n]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base-url", default="http://127.0.0.1:5678")
    ap.add_argument("--api-key-file", type=Path, default=CFG_DIR / "n8n_api_key")
    ap.add_argument("--secret-file", type=Path, default=CFG_DIR / "webhook_secret")
    ap.add_argument("--ids-file", type=Path, default=CFG_DIR / "n8n_ids.json")
    ap.add_argument("--query-roster", type=int, metavar="N", help="print latest N roster rows as JSON and exit")
    args = ap.parse_args(argv)
    try:
        key = read_secret_file(args.api_key_file)
        secret = read_secret_file(args.secret_file)
        api = Api(args.base_url, key, (key, secret))
        if args.query_roster is not None:
            print(json.dumps(query_roster(api, args.query_roster), indent=2))
            return 0
        ids = load_ids(args.ids_file)
        tids = {name: ensure_table(api, name, cols) for name, cols in TABLES.items()}
        ids["credential_id"] = ensure_credential(api, secret, ids)
        ids["tables"] = tids
        save_ids(args.ids_file, ids)
        wf = render_workflow(WORKFLOW_FILE.read_text(encoding="utf-8"), ids["credential_id"], tids["agent_events"], tids["agent_roster"])
        ids["workflow_id"] = ensure_workflow(api, wf)
        save_ids(args.ids_file, ids)
    except SetupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, ConfigError) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
