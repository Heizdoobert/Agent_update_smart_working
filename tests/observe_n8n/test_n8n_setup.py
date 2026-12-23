"""Tests for deploy/observe n8n deliverables (fake n8n over http.server, workflow/compose static checks)."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
OBS = ROOT / "deploy" / "observe"
WORKFLOW = OBS / "n8n" / "agent_events.workflow.json"
API_KEY = "test-api-key-AAAA1111"
SECRET = "test-webhook-secret-BBBB2222"

_spec = importlib.util.spec_from_file_location("n8n_setup", OBS / "n8n_setup.py")
assert _spec and _spec.loader
n8n_setup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(n8n_setup)


LINUX_HOST = "n8n_setup.py is a deploy script for the Linux host: it needs O_NOFOLLOW, uids and mode 0600 files"


class Fake:
    def __init__(self) -> None:
        self.tables: dict[str, dict[str, Any]] = {}
        self.workflows: dict[str, dict[str, Any]] = {}
        self.rows: dict[str, list[dict[str, Any]]] = {}
        self.creds: list[dict[str, Any]] = []
        self.log: list[tuple[str, str]] = []
        self.published: list[str] = []
        self.patched: list[tuple[str, Any]] = []
        self.next_id = 100


def make_handler(fake: Fake) -> type[BaseHTTPRequestHandler]:
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:
            pass

        def _send(self, code: int, obj: Any) -> None:
            raw = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _handle(self, method: str) -> None:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n)) if n else None
            path = self.path.split("?")[0]
            fake.log.append((method, path))
            if self.headers.get("X-N8N-API-KEY") != API_KEY:
                return self._send(401, {"message": "unauthorized"})
            fake.next_id += 1
            nid = str(fake.next_id)
            if path == "/api/v1/data-tables":
                if method == "GET":
                    return self._send(200, {"data": list(fake.tables.values()), "nextCursor": None})
                t = {"id": nid, "name": body["name"], "columns": body["columns"]}
                fake.tables[nid] = t
                fake.rows[nid] = []
                return self._send(201, t)
            m = re.fullmatch(r"/api/v1/data-tables/(\w+)(/rows)?", path)
            if m and m.group(1) in fake.tables:
                if m.group(2):
                    return self._send(200, {"data": fake.rows[m.group(1)], "nextCursor": None})
                return self._send(200, fake.tables[m.group(1)])
            m = re.fullmatch(r"/api/v1/credentials/(\w+)", path)
            if m and method == "PATCH":
                fake.patched.append((m.group(1), body))
                return self._send(200, {"id": m.group(1)})
            if path == "/api/v1/credentials" and method == "POST":
                fake.creds.append(body)
                return self._send(200, {"id": "cred" + nid, "name": body["name"]})
            if path == "/api/v1/workflows":
                if method == "GET":
                    return self._send(200, {"data": list(fake.workflows.values()), "nextCursor": None})
                fake.workflows[nid] = {"id": nid, **body}
                return self._send(200, fake.workflows[nid])
            m = re.fullmatch(r"/api/v1/workflows/(\w+)(/publish|/activate)?", path)
            if m and m.group(1) in fake.workflows:
                if m.group(2) == "/publish":
                    fake.published.append(m.group(1))
                    return self._send(200, {"active": True})
                if method == "PUT":
                    fake.workflows[m.group(1)] = {"id": m.group(1), **body}
                    return self._send(200, fake.workflows[m.group(1)])
            self._send(404, {"message": "not found"})

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

        def do_PUT(self) -> None:
            self._handle("PUT")

        def do_PATCH(self) -> None:
            self._handle("PATCH")

    return H


@pytest.fixture
def n8n() -> Iterator[tuple[Fake, str]]:
    if sys.platform == "win32":
        pytest.skip(LINUX_HOST)
    fake = Fake()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(fake))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield fake, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def _files(tmp: Path) -> list[str]:
    (tmp / "k").write_text(API_KEY + "\n")
    (tmp / "s").write_text(SECRET + "\n")
    for f in ("k", "s"):
        os.chmod(tmp / f, 0o600)
    return ["--api-key-file", str(tmp / "k"), "--secret-file", str(tmp / "s"), "--ids-file", str(tmp / "ids.json"),
            "--page-password-file", str(tmp / "pp")]


def _run(url: str, tmp: Path, *extra: str) -> int:
    return int(n8n_setup.main(["--base-url", url, *_files(tmp), *extra]))


def test_setup_creates_once_and_is_idempotent(n8n: tuple[Fake, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fake, url = n8n
    assert _run(url, tmp_path) == 0
    assert sorted(t["name"] for t in fake.tables.values()) == ["agent_events", "agent_roster"]
    assert len(fake.creds) == 2
    assert fake.creds[0]["data"] == {"name": "X-Agent-Events-Secret", "value": SECRET}
    assert fake.creds[1]["type"] == "httpBasicAuth" and fake.creds[1]["data"]["user"] == "viewer"
    assert sorted(w["name"] for w in fake.workflows.values()) == ["Agent events ingest", "Agent ledger pipeline", "Agent roster page"]
    assert len(fake.published) == 3  # n8n refuses to publish ingest while its sub-workflow (pipeline) is unpublished
    ids_path = tmp_path / "ids.json"
    assert oct(ids_path.stat().st_mode & 0o777) == "0o600"
    ids = json.loads(ids_path.read_text(encoding="utf-8"))
    assert ids["credential_id"].startswith("cred") and set(ids["tables"]) == {"agent_events", "agent_roster"}

    assert _run(url, tmp_path) == 0
    assert len(fake.tables) == 2 and len(fake.creds) == 2 and len(fake.workflows) == 3
    assert len(fake.published) == 6
    for key in ("workflow_id", "pipeline_workflow_id", "roster_page_workflow_id"):
        assert ("PUT", f"/api/v1/workflows/{ids[key]}") in fake.log
    assert fake.published.index(ids["pipeline_workflow_id"]) < fake.published.index(ids["workflow_id"])
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err and API_KEY not in out.out + out.err


def test_placeholders_replaced_in_created_workflow(n8n: tuple[Fake, str], tmp_path: Path) -> None:
    fake, url = n8n
    assert _run(url, tmp_path) == 0
    ids = json.loads((tmp_path / "ids.json").read_text(encoding="utf-8"))
    by_name = {w["name"]: json.dumps(w) for w in fake.workflows.values()}
    for text in by_name.values():
        assert "__" not in re.sub(r"__rl", "", text)
    wf_text = by_name["Agent events ingest"]
    assert ids["credential_id"] in wf_text
    assert ids["tables"]["agent_events"] in wf_text and ids["tables"]["agent_roster"] in wf_text
    assert f'"value": "{ids["pipeline_workflow_id"]}"' in wf_text  # ingest feeds the pipeline created first
    page = by_name["Agent roster page"]
    assert ids["tables"]["agent_events"] in page and ids["tables"]["agent_roster"] in page
    assert ids["page_credential_id"] in page and ids["credential_id"] not in page and SECRET not in page


def test_bad_perms_exit_2(n8n: tuple[Fake, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fake, url = n8n
    args = _files(tmp_path)
    os.chmod(tmp_path / "s", 0o644)
    assert n8n_setup.main(["--base-url", url, *args]) == 2
    os.chmod(tmp_path / "s", 0o600)
    (tmp_path / "k").unlink()
    assert n8n_setup.main(["--base-url", url, *args]) == 2
    assert fake.log == []
    assert SECRET not in capsys.readouterr().err


def test_query_roster_sorted_and_limited(n8n: tuple[Fake, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fake, url = n8n
    assert _run(url, tmp_path) == 0
    rid = next(t["id"] for t in fake.tables.values() if t["name"] == "agent_roster")
    fake.rows[rid] = [{"agent_id": f"a{i}", "updated_at": f"2026-12-21T10:0{i}:00.000Z"} for i in range(5)]
    capsys.readouterr()
    assert _run(url, tmp_path, "--query-roster", "2") == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["agent_id"] for r in rows] == ["a4", "a3"]


def _wf() -> dict[str, Any]:
    wf = json.loads(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(wf, dict)
    return wf


def test_workflow_static_shape() -> None:
    wf = _wf()
    nodes = {n["name"]: n for n in wf["nodes"]}
    assert len(nodes) == len(wf["nodes"])
    hook = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.webhook")
    assert hook["typeVersion"] >= 2 and hook["parameters"]["path"] == "agent-events"
    assert hook["parameters"]["httpMethod"] == "POST" and hook["parameters"]["authentication"] == "headerAuth"
    # a failed Data Table write must surface as non-2xx so the forwarder retries
    assert hook["parameters"]["responseMode"] == "lastNode" and hook["parameters"]["responseData"] == "noData"
    assert not any(n["type"] == "n8n-nodes-base.respondToWebhook" for n in wf["nodes"])
    # only the pipeline feed may swallow errors; every other node must fail loud
    feed = {"Is ledger event", "Feed pipeline"}
    assert all(not n.get("continueOnFail") and n.get("onError", "stopWorkflow") == "stopWorkflow" for n in wf["nodes"] if n["name"] not in feed)
    assert all(n["onError"] == "continueRegularOutput" for n in wf["nodes"] if n["name"] in feed)
    assert hook["credentials"]["httpHeaderAuth"] == {"id": "__CRED_ID__", "name": "agent-events-webhook"}
    for src, outs in wf["connections"].items():
        assert src in nodes
        for branch in outs["main"]:
            for link in branch:
                assert link["node"] in nodes
    dt = [n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.dataTable"]
    assert {n["parameters"]["operation"] for n in dt} == {"upsert"}  # history is never deleted
    assert all(n["typeVersion"] == 1.1 for n in dt)
    assert not any(n["type"] == "n8n-nodes-base.scheduleTrigger" for n in wf["nodes"])


def test_workflow_no_placeholders_after_substitution() -> None:
    raw = WORKFLOW.read_text(encoding="utf-8")
    assert {"__CRED_ID__", "__EVENTS_TABLE_ID__", "__ROSTER_TABLE_ID__"} <= set(re.findall(r"__[A-Z_]+__", raw))
    assert "__PIPELINE_WF_ID__" in raw
    wf = n8n_setup.render_workflow(raw, "c1", "t1", "t2", "p1")
    assert not re.findall(r"__[A-Z_]+__", json.dumps(wf))


def test_workflow_columns_match_setup_tables() -> None:
    for node in _wf()["nodes"]:
        p = node["parameters"]
        if p.get("operation") == "upsert":
            table = "agent_events" if "Upsert agent_events" == node["name"] else "agent_roster"
            assert set(p["columns"]["value"]) == {n for n, _ in n8n_setup.TABLES[table]}


def test_compose_loopback_and_pinned() -> None:
    text = (OBS / "docker-compose.yml").read_text(encoding="utf-8")
    ports = re.findall(r"^\s*-\s*[\"']?([\d.:]+:\d+:\d+)[\"']?\s*$", text, re.M)
    assert ports == ["127.0.0.1:5678:5678"]
    assert not re.search(r"^\s*-\s*[\"']?(?:0\.0\.0\.0:)?\d+:\d+", text, re.M)
    assert re.search(r"image:\s*\S+@sha256:[0-9a-f]{64}", text)
    assert "network_mode" not in text


# ---- review fixes ----------------------------------------------------------


def test_ignores_proxy_env_and_never_follows_redirects(n8n: tuple[Fake, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.setenv(var, "http://127.0.0.1:1")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    fake, url = n8n
    assert _run(url, tmp_path) == 0 and fake.tables  # reached the server directly, not the dead proxy

    seen: list[str | None] = []

    class Target(BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:
            pass

        def do_GET(self) -> None:
            seen.append(self.headers.get("X-N8N-API-KEY"))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    target = ThreadingHTTPServer(("127.0.0.1", 0), Target)
    threading.Thread(target=target.serve_forever, daemon=True).start()

    class Redirector(BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:
            pass

        def do_GET(self) -> None:
            self.send_response(307)
            self.send_header("Location", f"http://127.0.0.1:{target.server_address[1]}/x")
            self.send_header("Content-Length", "0")
            self.end_headers()

    redir = ThreadingHTTPServer(("127.0.0.1", 0), Redirector)
    threading.Thread(target=redir.serve_forever, daemon=True).start()
    try:
        api = n8n_setup.Api(f"http://127.0.0.1:{redir.server_address[1]}", API_KEY, (API_KEY, SECRET))
        with pytest.raises(n8n_setup.SetupError, match="307"):
            api.ok("GET", "/api/v1/workflows")
        assert seen == []  # the API key never reached the redirect target
    finally:
        for srv in (redir, target):
            srv.shutdown()
            srv.server_close()


def test_error_text_masks_secret_before_truncating() -> None:
    api = n8n_setup.Api("http://x", API_KEY, (API_KEY, SECRET))
    api.call = lambda *a, **k: (500, {"message": "a" * 170 + API_KEY + " " + SECRET})  # type: ignore[method-assign]
    with pytest.raises(n8n_setup.SetupError) as ei:
        api.ok("GET", "/p")
    text = str(ei.value)
    assert API_KEY[:6] not in text and SECRET[:6] not in text and "[REDACTED]" in text


@pytest.mark.skipif(sys.platform == "win32", reason=LINUX_HOST)
def test_read_secret_file_refuses_symlink_fifo_and_bad_owner_mode(tmp_path: Path) -> None:
    good = tmp_path / "good"
    good.write_text("v\n")
    good.chmod(0o600)
    assert n8n_setup.read_secret_file(good) == "v"
    link = tmp_path / "link"
    link.symlink_to(good)
    with pytest.raises(n8n_setup.ConfigError):
        n8n_setup.read_secret_file(link)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo, 0o600)
    with pytest.raises(n8n_setup.ConfigError):
        n8n_setup.read_secret_file(fifo)
    good.chmod(0o640)
    with pytest.raises(n8n_setup.ConfigError):
        n8n_setup.read_secret_file(good)
    with pytest.raises(n8n_setup.ConfigError):
        n8n_setup.read_secret_file(tmp_path / "missing")


def test_missing_column_that_cannot_be_added_exits_1(n8n: tuple[Fake, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fake, url = n8n
    fake.tables["7"] = {"id": "7", "name": "agent_events", "columns": [{"name": "event_id", "type": "string"}]}
    fake.rows["7"] = []
    assert _run(url, tmp_path) == 1
    assert "column" in capsys.readouterr().err
    assert fake.workflows == {}  # did not go on to deploy a workflow against an incomplete table


def test_render_fails_when_placeholder_left() -> None:
    with pytest.raises(n8n_setup.SetupError, match="__NEW_PLACEHOLDER__"):
        n8n_setup.render_workflow('{"name":"n","nodes":[{"a":"__NEW_PLACEHOLDER__"}],"connections":{},"settings":{}}', "c", "t1", "t2")


def test_rotate_secret_patches_credential_in_place(n8n: tuple[Fake, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fake, url = n8n
    assert _run(url, tmp_path) == 0
    cred_id = json.loads((tmp_path / "ids.json").read_text(encoding="utf-8"))["credential_id"]
    new = "rotated-secret-CCCC3333"
    args = _files(tmp_path)
    (tmp_path / "s").write_text(new + "\n")
    capsys.readouterr()
    assert n8n_setup.main(["--base-url", url, *args, "--rotate-secret"]) == 0
    assert fake.patched == [(cred_id, {"data": {"name": "X-Agent-Events-Secret", "value": new}})]
    assert len(fake.creds) == 2
    out = capsys.readouterr()
    assert new not in out.out + out.err and API_KEY not in out.out + out.err


def test_rotate_secret_without_known_credential_exits_1(n8n: tuple[Fake, str], tmp_path: Path) -> None:
    fake, url = n8n
    assert _run(url, tmp_path, "--rotate-secret") == 1
    assert fake.patched == [] and fake.creds == []


def test_source_tool_in_both_tables_and_workflow() -> None:
    for t in ("agent_events", "agent_roster"):
        assert ("source_tool", "string") in n8n_setup.TABLES[t]
    wf = json.loads(WORKFLOW.read_text(encoding="utf-8"))
    code = next(n for n in wf["nodes"] if n["type"] == "n8n-nodes-base.code")["parameters"]["jsCode"]
    assert code.count("source_tool:") == 2 and "'unknown'" in code and "'claude-code'" in code
    for t in ("agent_events", "agent_roster"):
        cols = next(n for n in wf["nodes"] if n["name"] == f"Upsert {t}")["parameters"]["columns"]
        assert cols["value"]["source_tool"] == "={{ $json.source_tool }}"
        col = next(c for c in cols["schema"] if c["id"] == "source_tool")
        assert col["type"] == "string" and col["displayName"] == "source_tool"


def test_ensure_table_adds_uid_to_existing_roster() -> None:
    added: list[dict[str, str]] = []

    class StubApi:
        def list_all(self, path: str) -> list[dict[str, str]]:
            return [{"id": "9", "name": "agent_roster"}]

        def ok(self, method: str, path: str, body: object = None) -> dict[str, object]:
            return {"columns": [{"name": n} for n, _ in n8n_setup.TABLES["agent_roster"] if n != "uid"]}

        def call(self, method: str, path: str, body: dict[str, str]) -> tuple[int, None]:
            added.append(body)
            return 200, None

    n8n_setup.ensure_table(StubApi(), "agent_roster", n8n_setup.TABLES["agent_roster"])  # type: ignore[arg-type]
    assert added == [{"name": "uid", "type": "number"}]


# ---- roster page basic auth ---------------------------------------------------


def test_page_password_file_created_0600_reused_never_leaked(n8n: tuple[Fake, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fake, url = n8n
    assert _run(url, tmp_path) == 0
    pp = tmp_path / "pp"
    assert oct(pp.stat().st_mode & 0o777) == "0o600"
    pw = pp.read_text(encoding="utf-8").strip()
    assert len(pw) >= 24
    assert fake.creds[1]["data"] == {"user": "viewer", "password": pw}
    out = capsys.readouterr()
    assert str(pp) in out.out and "mode 0600" in out.out and "password created" in out.out
    blobs = out.out + out.err + json.dumps(list(fake.workflows.values())) + (tmp_path / "ids.json").read_text(encoding="utf-8")
    assert pw not in blobs

    assert _run(url, tmp_path) == 0  # idempotent: same file, same credential, no PATCH
    assert pp.read_text(encoding="utf-8").strip() == pw and len(fake.creds) == 2 and fake.patched == []
    out = capsys.readouterr()
    assert "password reused" in out.out and pw not in out.out + out.err


def test_lost_password_file_is_regenerated_and_pushed_to_existing_credential(n8n: tuple[Fake, str], tmp_path: Path) -> None:
    fake, url = n8n
    assert _run(url, tmp_path) == 0
    ids = json.loads((tmp_path / "ids.json").read_text(encoding="utf-8"))
    old = (tmp_path / "pp").read_text(encoding="utf-8")
    (tmp_path / "pp").unlink()
    assert _run(url, tmp_path) == 0
    new = (tmp_path / "pp").read_text(encoding="utf-8")
    assert new != old and len(fake.creds) == 2
    assert fake.patched == [(ids["page_credential_id"], {"data": {"user": "viewer", "password": new.strip()}})]


def test_bad_password_file_mode_refused(n8n: tuple[Fake, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fake, url = n8n
    (tmp_path / "pp").write_text("hunter2-hunter2-hunter2-hunter2\n")
    (tmp_path / "pp").chmod(0o644)
    assert _run(url, tmp_path) == 2
    assert fake.workflows == {} and "hunter2" not in capsys.readouterr().err
