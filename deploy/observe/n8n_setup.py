#!/usr/bin/env python3
"""Idempotent n8n bring-up for agent observability (stdlib only, py3.11+).

Creates data tables agent_events / agent_roster, the httpHeaderAuth credential and three workflows
(placeholders substituted): "Agent ledger pipeline" (sub-workflow), "Agent roster page"
(GET /webhook/agents) and "Agent events ingest". All are published: n8n refuses a caller whose sub-workflow is not.
Prints only ids, names and status; never the API key or the webhook secret.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

CRED_NAME = "agent-events-webhook"
PAGE_CRED_NAME = "agent-roster-page"
PAGE_USER = "viewer"
HEADER_NAME = "X-Agent-Events-Secret"
WF_NAME = "Agent events ingest"
WF_DIR = Path(__file__).resolve().parent / "n8n"
WORKFLOW_FILE = WF_DIR / "agent_events.workflow.json"
PIPELINE_FILE = WF_DIR / "agent_ledger_pipeline.workflow.json"
ROSTER_PAGE_FILE = WF_DIR / "agent_roster_page.workflow.json"
CFG_DIR = Path.home() / ".config" / "agent-events"
OWNER_EMAIL = "owner@agent-system.local"
KEY_SCOPES = [
    "credential:create", "credential:update", "workflow:create", "workflow:read", "workflow:update", "workflow:list", "workflow:activate",
    "dataTable:create", "dataTable:read", "dataTable:list", "dataTableColumn:create", "dataTableColumn:read", "dataTableRow:read",
]

TABLES: dict[str, list[tuple[str, str]]] = {
    "agent_events": [
        ("event_id", "string"), ("ts", "date"), ("pool", "string"), ("host", "string"), ("user", "string"),
        ("uid", "number"), ("session_id", "string"), ("agent_id", "string"), ("agent_type", "string"),
        ("event", "string"), ("tool_name", "string"), ("tool_use_id", "string"), ("model", "string"),
        ("cwd", "string"), ("input", "string"), ("output", "string"), ("meta", "string"), ("truncated", "boolean"),
        ("source_tool", "string"),
    ],
    "agent_roster": [
        ("agent_id", "string"), ("parent_id", "string"), ("session_id", "string"), ("pool", "string"),
        ("host", "string"), ("user", "string"), ("role", "string"), ("agent_type", "string"),
        ("model_tier", "string"), ("status", "string"), ("started_at", "date"), ("ended_at", "date"),
        ("last_action", "string"), ("tool_calls", "number"), ("updated_at", "date"), ("uid", "number"),
        ("source_tool", "string"),
    ],
}


class SetupError(Exception):
    """Runtime/API failure (exit 1)."""


class ConfigError(SetupError):
    """Bad credential file (exit 2)."""


def read_secret_file(path: Path) -> str:
    """Read a 0600, self-owned file; raise SetupError (exit 2) otherwise. Message never contains content."""
    try:  # O_NOFOLLOW + O_NONBLOCK: never follow a symlink, never block on a FIFO; checks run on the opened fd
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as exc:
        raise ConfigError(f"cannot open {path}: {exc.strerror}") from exc
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o600:
            raise ConfigError(f"{path} must be a regular file, mode 0600, owned by uid {os.getuid()}")
        value = fh.read(1 << 16).decode("utf-8", "replace").strip()
    if not value:
        raise ConfigError(f"{path} is empty")
    return value


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # a 3xx surfaces as HTTPError: the API key is never replayed to another URL


# No proxy (env proxies would see the API key) and no redirects.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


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
            with _OPENER.open(req, timeout=30) as resp:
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
            msg = json.dumps(payload) if payload is not None else ""
            for secret in self.redact:  # mask first, truncate after: a secret must not straddle the cut
                msg = msg.replace(secret, "[REDACTED]")
            raise SetupError(f"{method} {path} -> HTTP {status} {msg[:200]}")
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
        if not 200 <= status < 300:
            raise SetupError(f"table {name} id={tid}: cannot add column {n} (HTTP {status})")
        print(f"table {name} id={tid} column {n} added")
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


def ensure_page_password(path: Path, suffix: str = "") -> bool:
    """Create a password file (0600, O_EXCL, random) if absent. True when newly created. Never prints the value."""
    if os.path.lexists(path):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(secrets.token_urlsafe(24) + suffix + "\n")
    return True


def ensure_page_credential(api: Api, password: str, ids: dict[str, Any], fresh: bool) -> str:
    """httpBasicAuth credential for the roster page. A freshly generated password is pushed into an already known credential."""
    data = {"user": PAGE_USER, "password": password}
    cid = ids.get("page_credential_id")
    if cid:
        if fresh:
            api.ok("PATCH", f"/api/v1/credentials/{urllib.parse.quote(str(cid), safe='')}", {"data": data})
            print(f"credential {PAGE_CRED_NAME} id={cid} password updated")
        else:
            print(f"credential {PAGE_CRED_NAME} id={cid} exists (from n8n_ids.json)")
        return str(cid)
    created = api.ok("POST", "/api/v1/credentials", {"name": PAGE_CRED_NAME, "type": "httpBasicAuth", "data": data})
    print(f"credential {PAGE_CRED_NAME} id={created['id']} created")
    return str(created["id"])


def wait_ready(base_url: str, timeout: float = 180) -> None:
    """Wait until a just started n8n has finished its database migrations."""
    end = time.monotonic() + timeout
    while True:
        try:
            with _OPENER.open(base_url.rstrip("/") + "/healthz/readiness", timeout=5):
                return
        except OSError as exc:
            if time.monotonic() > end:
                raise SetupError(f"n8n is not ready after {timeout:.0f} s: {exc}") from exc
            time.sleep(2)


def bootstrap_api_key(base_url: str, key_file: Path, owner_file: Path) -> None:
    """First run only: create the n8n owner with a random password (owner_file) and an API key (key_file). Prints no secret.

    An instance whose owner was made by hand is refused: its API key has to come from that owner.
    Uses n8n's internal /rest API, because the public API needs the key that is created here.
    """
    if os.path.lexists(key_file):
        return

    def rest(method: str, path: str, body: Any = None, cookie: str = "") -> tuple[Any, str]:
        req = urllib.request.Request(base_url.rstrip("/") + path, None if body is None else json.dumps(body).encode(), method=method)
        req.add_header("Content-Type", "application/json")
        if cookie:
            req.add_header("Cookie", cookie)
        try:
            with _OPENER.open(req, timeout=30) as resp:
                cookies = resp.headers.get_all("Set-Cookie") or []
                return json.loads(resp.read())["data"], "; ".join(c.split(";")[0] for c in cookies)
        except (OSError, ValueError, KeyError, TypeError) as exc:  # HTTPError and URLError are OSError; bodies are not echoed
            raise SetupError(f"{method} {path}: {exc}") from exc

    new = rest("GET", "/rest/settings")[0]["userManagement"]["showSetupOnFirstLoad"]
    if not new and not os.path.lexists(owner_file):
        raise ConfigError(f"n8n already has an owner: create an API key in n8n (Settings > n8n API) and save it to {key_file}, mode 0600")
    ensure_page_password(owner_file, "A1")  # n8n wants an upper case letter and a digit
    password = read_secret_file(owner_file)
    if new:
        rest("POST", "/rest/owner/setup", {"email": OWNER_EMAIL, "firstName": "Agent", "lastName": "System", "password": password})
    _, cookie = rest("POST", "/rest/login", {"emailOrLdapLoginId": OWNER_EMAIL, "password": password})
    body = {"label": f"agent-system {secrets.token_hex(3)}", "scopes": KEY_SCOPES, "expiresAt": None}
    created, _ = rest("POST", "/rest/api-keys", body, cookie)
    fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(created["rawApiKey"] + "\n")
    print(f"n8n owner {OWNER_EMAIL} ready (password in {owner_file}); API key saved in {key_file}")


def rotate_secret(api: Api, secret: str, ids: dict[str, Any]) -> None:
    cid = ids.get("credential_id")
    if not cid:
        raise SetupError("no credential_id in ids file; run setup first")
    api.ok("PATCH", f"/api/v1/credentials/{urllib.parse.quote(str(cid), safe='')}", {"data": {"name": HEADER_NAME, "value": secret}})
    print(f"credential {CRED_NAME} id={cid} secret rotated")


def render_workflow(
    template: str, cred_id: str, events_id: str, roster_id: str, pipeline_id: str | None = None, page_cred_id: str | None = None
) -> dict[str, Any]:
    subs = [("__CRED_ID__", cred_id), ("__EVENTS_TABLE_ID__", events_id), ("__ROSTER_TABLE_ID__", roster_id)]
    if pipeline_id is not None:
        subs.append(("__PIPELINE_WF_ID__", pipeline_id))
    if page_cred_id is not None:
        subs.append(("__PAGE_CRED_ID__", page_cred_id))
    for ph, val in subs:
        template = template.replace(ph, json.dumps(val)[1:-1])
    left = sorted(set(re.findall(r"__[A-Z][A-Z_]*__", template)))
    if left:
        raise SetupError(f"unsubstituted placeholders in workflow: {', '.join(left)}")
    wf = json.loads(template)
    return {k: wf[k] for k in ("name", "nodes", "connections", "settings")}


def ensure_workflow(api: Api, wf: dict[str, Any]) -> str:
    name = str(wf["name"])
    found = next((w for w in api.list_all("/api/v1/workflows") if w.get("name") == name), None)
    if found is None:
        wid = str(api.ok("POST", "/api/v1/workflows", wf)["id"])
        print(f"workflow {name} id={wid} created")
    else:
        wid = str(found["id"])
        api.ok("PUT", f"/api/v1/workflows/{wid}", wf)
        print(f"workflow {name} id={wid} updated")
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
    ap.add_argument("--page-password-file", type=Path, default=CFG_DIR / "roster_page_password")
    ap.add_argument("--ids-file", type=Path, default=CFG_DIR / "n8n_ids.json")
    ap.add_argument("--bootstrap", action="store_true", help="wait for n8n and, when it is new, create the owner account and the API key")
    ap.add_argument("--rotate-secret", action="store_true", help="push the current secret file into the existing credential and exit")
    ap.add_argument("--query-roster", type=int, metavar="N", help="print latest N roster rows as JSON and exit")
    args = ap.parse_args(argv)
    try:
        if args.bootstrap:
            wait_ready(args.base_url)
            bootstrap_api_key(args.base_url, args.api_key_file, args.api_key_file.with_name("n8n_owner_password"))
        key = read_secret_file(args.api_key_file)
        secret = read_secret_file(args.secret_file)
        api = Api(args.base_url, key, (key, secret))
        if args.query_roster is not None:
            print(json.dumps(query_roster(api, args.query_roster), indent=2))
            return 0
        ids = load_ids(args.ids_file)
        if args.rotate_secret:
            rotate_secret(api, secret, ids)
            return 0
        tids = {name: ensure_table(api, name, cols) for name, cols in TABLES.items()}
        ids["credential_id"] = ensure_credential(api, secret, ids)
        ids["tables"] = tids
        fresh = ensure_page_password(args.page_password_file)
        page_pw = read_secret_file(args.page_password_file)  # refuses a symlink, wrong owner or mode before anything is sent
        api.redact = (*api.redact, page_pw)
        pst = args.page_password_file.stat()
        mode = f"{stat.S_IMODE(pst.st_mode):04o}"
        print(f"roster page password file {args.page_password_file} mode {mode} uid {pst.st_uid} size {pst.st_size}")
        print(f"roster page password {'created' if fresh else 'reused'}; user {PAGE_USER}")
        ids["page_credential_id"] = ensure_page_credential(api, page_pw, ids, fresh)
        save_ids(args.ids_file, ids)
        # Order matters: ingest calls the pipeline by id, so the pipeline workflow must exist first.
        ev, ro = tids["agent_events"], tids["agent_roster"]
        pipe = render_workflow(PIPELINE_FILE.read_text(encoding="utf-8"), ids["credential_id"], ev, ro)
        ids["pipeline_workflow_id"] = ensure_workflow(api, pipe)
        page_tpl = ROSTER_PAGE_FILE.read_text(encoding="utf-8")
        page = render_workflow(page_tpl, ids["credential_id"], ev, ro, page_cred_id=ids["page_credential_id"])
        ids["roster_page_workflow_id"] = ensure_workflow(api, page)
        save_ids(args.ids_file, ids)
        wf = render_workflow(WORKFLOW_FILE.read_text(encoding="utf-8"), ids["credential_id"], ev, ro, ids["pipeline_workflow_id"])
        ids["workflow_id"] = ensure_workflow(api, wf)
        save_ids(args.ids_file, ids)
    except SetupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, ConfigError) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
