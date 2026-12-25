"""Exact-output killers for cli.commands.memory (mutation round 5).

Covers ``cmd_memory`` (index / search / recipe-record / recipe-get) and
``cmd_skill`` (list / get / inject), which live in the same module. Every test
runs the real CLI entry (``main``) or the handler in-process against real
SQLite and a real filesystem under ``tmp_path``. Storage is never mocked.
Embeddings are disabled through ``AGENT_SYSTEM_NO_EMBED`` so ranking is the
deterministic keyword (FTS5/BM25) branch.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from agent_system.cli.commands.memory import cmd_memory, cmd_skill
from agent_system.cli.main import main
from agent_system.core.contracts import TraceRecord
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.semantic import SemanticMemory, checkout_of


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "db"))
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    yield tmp_path


def run(capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, str, str]:
    rc = main(argv)
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def index(capsys: pytest.CaptureFixture[str], doc_id: str, content: str, category: str | None = None) -> None:
    argv = ["memory", "index", "--id", doc_id, "--content", content]
    if category is not None:
        argv += ["--category", category]
    rc, _, _ = run(capsys, argv)
    assert rc == 0


def search_ids(capsys: pytest.CaptureFixture[str], argv: list[str]) -> list[str]:
    rc, out, _ = run(capsys, ["memory", "search", *argv])
    assert rc == 0
    return [item["id"] for item in json.loads(out)]


def make_skill(root: Path, dirname: str, text: str) -> Path:
    skill_dir = root / dirname
    skill_dir.mkdir(parents=True, exist_ok=True)
    path = skill_dir / "SKILL.md"
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


ALPHA_TEXT = "---\nname: alpha\ndescription: Alpha skill\ntags: [x, y]\n---\n# Alpha\nDo alpha things.\n"


# ── memory index ──────────────────────────────────────────────────────────


def test_index_reports_id_and_explicit_category(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = run(
        capsys,
        ["memory", "index", "--id", "d1", "--content", "Redis timeout fix", "--category", "ops"],
    )
    assert rc == 0
    assert out == "Indexed document 'd1' into category 'ops'.\n"
    assert err == ""


def test_index_without_category_uses_general(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, _ = run(capsys, ["memory", "index", "--id", "d2", "--content", "Redis cache notes"])
    assert rc == 0
    assert out == "Indexed document 'd2' into category 'general'.\n"

    rc, out, _ = run(capsys, ["memory", "search", "--query", "redis"])
    assert rc == 0
    assert json.loads(out)[0]["category"] == "general"


# ── memory search ─────────────────────────────────────────────────────────


def test_search_on_empty_store_prints_empty_array(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = run(capsys, ["memory", "search", "--query", "anything"])
    assert rc == 0
    assert out == "[]\n"
    assert err == ""


def test_search_prints_exact_json_item_shape(capsys: pytest.CaptureFixture[str]) -> None:
    index(capsys, "d1", "Redis timeout fix", category="ops")

    rc, out, err = run(capsys, ["memory", "search", "--query", "redis"])
    assert rc == 0
    # score is round(1/(60+1), 6): the keyword branch is the only one that matches
    assert out == ('[\n  {\n    "id": "d1",\n    "category": "ops",\n    "score": 0.016393,\n    "content": "Redis timeout fix"\n  }\n]\n')
    assert err == ""


def test_search_emits_unicode_without_escapes(capsys: pytest.CaptureFixture[str]) -> None:
    index(capsys, "d1", "Redis timeout tiếng Việt", category="ops")

    _, out, _ = run(capsys, ["memory", "search", "--query", "redis"])
    assert '"content": "Redis timeout tiếng Việt"' in out
    assert "\\u" not in out


def test_search_default_top_k_is_three(capsys: pytest.CaptureFixture[str]) -> None:
    for i in range(5):
        index(capsys, f"m{i}", "alpha " * (i + 1) + "filler text")

    assert search_ids(capsys, ["--query", "alpha"]) == ["m4", "m2", "m3"]  # sandwich: rank 2 last


def test_search_top_k_limits_results(capsys: pytest.CaptureFixture[str]) -> None:
    for i in range(5):
        index(capsys, f"m{i}", "alpha " * (i + 1) + "filler text")

    assert search_ids(capsys, ["--query", "alpha", "--top-k", "2"]) == ["m4", "m3"]
    assert search_ids(capsys, ["--query", "alpha", "--top-k", "1"]) == ["m4"]


def test_search_category_filter_keeps_only_matching_category(capsys: pytest.CaptureFixture[str]) -> None:
    for i in range(5):
        index(capsys, f"m{i}", "alpha " * (i + 1) + "filler text", category="ops" if i % 2 else "general")

    assert search_ids(capsys, ["--query", "alpha", "--category", "ops"]) == ["m3", "m1"]
    assert search_ids(capsys, ["--query", "alpha", "--category", "missing"]) == []


def test_search_without_match_returns_empty_array(capsys: pytest.CaptureFixture[str]) -> None:
    index(capsys, "d1", "Redis timeout fix", category="ops")
    assert search_ids(capsys, ["--query", "zzz"]) == []


def test_search_without_expand_flag_returns_plain_content(capsys: pytest.CaptureFixture[str], isolated_env: Path) -> None:
    SemanticMemory().index_document("p1", "deploy pipeline failure notes", category="ops", metadata={"issue_key": "k9", "task_id": "t9"})
    EpisodicMemory().record_recipe("k9", "rotate the token")
    EpisodicMemory().record_trace(
        TraceRecord(task_id="t9", step_index=0, action="build", observation="failed step", reward=0.0, done=True, timestamp=1.0)
    )

    rc, out, _ = run(capsys, ["memory", "search", "--query", "deploy"])
    assert rc == 0
    assert json.loads(out)[0]["content"] == "deploy pipeline failure notes"


def test_search_expand_parents_appends_recipe_and_trace(capsys: pytest.CaptureFixture[str], isolated_env: Path) -> None:
    SemanticMemory().index_document("p1", "deploy pipeline failure notes", category="ops", metadata={"issue_key": "k9", "task_id": "t9"})
    EpisodicMemory().record_recipe("k9", "rotate the token")
    EpisodicMemory().record_trace(
        TraceRecord(task_id="t9", step_index=0, action="build", observation="failed step", reward=0.0, done=True, timestamp=1.0)
    )

    rc, out, err = run(capsys, ["memory", "search", "--query", "deploy", "--expand-parents"])
    assert rc == 0
    assert err == ""
    item = json.loads(out)[0]
    # Parent-context layout is current behaviour (recipe block, then trace block).
    assert item == {
        "id": "p1",
        "category": "ops",
        "score": 0.016393,
        "content": (
            "deploy pipeline failure notes\n\n[RECOVERY RECIPE k9]\nrotate the token\n\n[PARENT TRACE t9]\nstep 0: build -> failed step"
        ),
    }


def test_search_expand_parents_only_applies_to_top_three(capsys: pytest.CaptureFixture[str], isolated_env: Path) -> None:
    sm = SemanticMemory()
    for i in range(4):
        sm.index_document(f"e{i}", "alpha " * (4 - i) + "filler", category="ops", metadata={"issue_key": f"k{i}"})
        EpisodicMemory().record_recipe(f"k{i}", f"recipe {i}")

    rc, out, _ = run(capsys, ["memory", "search", "--query", "alpha", "--top-k", "4", "--expand-parents"])
    assert rc == 0
    items = json.loads(out)
    assert [item["id"] for item in items] == ["e0", "e2", "e3", "e1"]  # sandwich: rank 2 last
    for item in (items[0], items[1], items[3]):  # ranks 1, 3, 2
        assert "[RECOVERY RECIPE" in item["content"]
    assert items[2]["content"] == "alpha filler"


# ── recipe-record / recipe-get ────────────────────────────────────────────


def test_recipe_record_reports_key(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = run(capsys, ["memory", "recipe-record", "--key", "k1", "--recipe", "restart redis"])
    assert rc == 0
    assert out == "Recorded recovery recipe for 'k1'.\n"
    assert err == ""


def test_recipe_get_prints_stored_fields_as_indented_json(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, ["memory", "recipe-record", "--key", "k1", "--recipe", "restart redis"])

    rc, out, err = run(capsys, ["memory", "recipe-get", "--key", "k1"])
    assert rc == 0
    assert err == ""
    payload = json.loads(out)
    assert payload["issue_key"] == "k1"
    assert payload["recipe"] == "restart redis"
    assert payload["tags"] == []
    assert payload["success_count"] == 1
    assert isinstance(payload["last_used"], float)
    expected = EpisodicMemory(checkout=checkout_of(".")).lookup_recipe("k1")
    assert expected is not None
    assert out == json.dumps(dict(expected), indent=2, ensure_ascii=False) + "\n"


def test_recipe_record_twice_reinforces_and_replaces_text(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, ["memory", "recipe-record", "--key", "k1", "--recipe", "restart redis"])
    run(capsys, ["memory", "recipe-record", "--key", "k1", "--recipe", "restart redis twice"])

    _, out, _ = run(capsys, ["memory", "recipe-get", "--key", "k1"])
    payload = json.loads(out)
    assert payload["recipe"] == "restart redis twice"
    assert payload["success_count"] == 2


def test_recipe_get_emits_unicode_without_escapes(capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, ["memory", "recipe-record", "--key", "k1", "--recipe", "khởi động lại"])

    _, out, _ = run(capsys, ["memory", "recipe-get", "--key", "k1"])
    assert '"recipe": "khởi động lại"' in out
    assert "\\u" not in out


def test_recipe_get_missing_key_reports_on_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = run(capsys, ["memory", "recipe-get", "--key", "nope"])
    assert rc == 1
    assert out == ""
    assert err == "No recipe found for 'nope'.\n"


# ── unknown memory action ─────────────────────────────────────────────────


def test_unknown_memory_action_writes_stderr_and_returns_1(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cmd_memory(argparse.Namespace(memory_action="bogus"))
    captured = capsys.readouterr()
    assert rc == 1
    assert captured.out == ""
    assert captured.err == "Unknown memory action.\n"


# ── skill list ────────────────────────────────────────────────────────────


def test_skill_list_empty_root_prints_empty_array(capsys: pytest.CaptureFixture[str], isolated_env: Path) -> None:
    root = isolated_env / "empty_root"
    root.mkdir()
    rc, out, err = run(capsys, ["skill", "list", "--root-dir", str(root)])
    assert rc == 0
    assert out == "[]\n"
    assert err == ""


def test_skill_list_prints_sorted_names(capsys: pytest.CaptureFixture[str], isolated_env: Path) -> None:
    root = isolated_env / "skills"
    make_skill(root, "beta", "Beta body only\n")
    make_skill(root, "alpha", ALPHA_TEXT)

    rc, out, _ = run(capsys, ["skill", "list", "--root-dir", str(root)])
    assert rc == 0
    assert out == '[\n  "alpha",\n  "beta"\n]\n'


def test_skill_list_defaults_root_to_cwd(capsys: pytest.CaptureFixture[str], isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    other = isolated_env / "other"
    other.mkdir()
    root = isolated_env / "cwd_root"
    make_skill(root, "gamma", "Gamma body\n")

    monkeypatch.chdir(other)
    _, out, _ = run(capsys, ["skill", "list"])
    assert out == "[]\n"

    monkeypatch.chdir(root)
    _, out, _ = run(capsys, ["skill", "list"])
    assert out == '[\n  "gamma"\n]\n'


def test_skill_list_root_dir_overrides_cwd(capsys: pytest.CaptureFixture[str], isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty_cwd = isolated_env / "empty_cwd"
    empty_cwd.mkdir()
    root = isolated_env / "explicit"
    make_skill(root, "gamma", "Gamma body\n")
    monkeypatch.chdir(empty_cwd)

    _, out, _ = run(capsys, ["skill", "list", "--root-dir", str(root)])
    assert out == '[\n  "gamma"\n]\n'


# ── skill get ─────────────────────────────────────────────────────────────


def test_skill_get_prints_metadata_path_and_sha256(capsys: pytest.CaptureFixture[str], isolated_env: Path) -> None:
    root = isolated_env / "skills"
    path = make_skill(root, "alpha", ALPHA_TEXT)

    rc, out, err = run(capsys, ["skill", "get", "--name", "alpha", "--root-dir", str(root)])
    assert rc == 0
    assert err == ""
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert out == (
        "{\n"
        '  "name": "alpha",\n'
        '  "description": "Alpha skill",\n'
        '  "instructions": "# Alpha\\nDo alpha things.",\n'
        f'  "path": {json.dumps(str(path.resolve()), ensure_ascii=False)},\n'
        f'  "sha256": "{digest}"\n'
        "}\n"
    )


def test_skill_get_without_frontmatter_uses_dir_name_and_empty_description(capsys: pytest.CaptureFixture[str], isolated_env: Path) -> None:
    root = isolated_env / "skills"
    make_skill(root, "beta", "Beta body only\n")

    rc, out, _ = run(capsys, ["skill", "get", "--name", "beta", "--root-dir", str(root)])
    assert rc == 0
    payload = json.loads(out)
    assert payload["name"] == "beta"
    assert payload["description"] == ""
    assert payload["instructions"] == "Beta body only\n"


def test_skill_get_missing_reports_on_stderr(capsys: pytest.CaptureFixture[str], isolated_env: Path) -> None:
    root = isolated_env / "skills"
    root.mkdir()
    rc, out, err = run(capsys, ["skill", "get", "--name", "nope", "--root-dir", str(root)])
    assert rc == 1
    assert out == ""
    assert err == "Skill 'nope' not found.\n"


# ── skill inject ──────────────────────────────────────────────────────────


def test_skill_inject_joins_in_requested_order_and_strips_blank_names(capsys: pytest.CaptureFixture[str], isolated_env: Path) -> None:
    root = isolated_env / "skills"
    make_skill(root, "beta", "Beta body only\n")
    make_skill(root, "alpha", ALPHA_TEXT)

    rc, out, err = run(capsys, ["skill", "inject", "--names", " beta , alpha ,,", "--root-dir", str(root)])
    assert rc == 0
    assert err == ""
    assert out == (
        "## Injected Dynamic Skills\n\n"
        "### Skill: beta\n**Description:** \n\nBeta body only\n\n\n---\n\n"
        "### Skill: alpha\n**Description:** Alpha skill\n\n# Alpha\nDo alpha things.\n"
    )


def test_skill_inject_unknown_name_yields_bare_newline(capsys: pytest.CaptureFixture[str], isolated_env: Path) -> None:
    root = isolated_env / "skills"
    make_skill(root, "alpha", ALPHA_TEXT)

    rc, out, err = run(capsys, ["skill", "inject", "--names", "nope", "--root-dir", str(root)])
    assert rc == 0
    assert out == "\n"
    assert err == ""


def test_skill_inject_only_separators_yields_bare_newline(capsys: pytest.CaptureFixture[str], isolated_env: Path) -> None:
    root = isolated_env / "skills"
    make_skill(root, "alpha", ALPHA_TEXT)

    rc, out, _ = run(capsys, ["skill", "inject", "--names", " , ,", "--root-dir", str(root)])
    assert rc == 0
    assert out == "\n"


def test_skill_inject_default_budget_is_3072_bytes(capsys: pytest.CaptureFixture[str], isolated_env: Path) -> None:
    root = isolated_env / "skills"
    make_skill(root, "big", "---\nname: big\ndescription: Big one\n---\n" + "a" * 5000 + "\n")

    rc, default_out, _ = run(capsys, ["skill", "inject", "--names", "big", "--root-dir", str(root)])
    assert rc == 0
    # 3072 content bytes plus the trailing newline added by the handler
    assert len(default_out.encode("utf-8")) == 3073
    assert default_out.endswith("... [TRUNCATED]\n")

    _, explicit_out, _ = run(capsys, ["skill", "inject", "--names", "big", "--max-bytes", "3072", "--root-dir", str(root)])
    assert explicit_out == default_out

    _, wider_out, _ = run(capsys, ["skill", "inject", "--names", "big", "--max-bytes", "3073", "--root-dir", str(root)])
    assert len(wider_out.encode("utf-8")) == 3074


def test_skill_inject_small_budget_truncates_exact_text(capsys: pytest.CaptureFixture[str], isolated_env: Path) -> None:
    root = isolated_env / "skills"
    make_skill(root, "alpha", ALPHA_TEXT)

    # Current behaviour: the truncator cuts at the byte budget and appends a marker.
    rc, out, _ = run(capsys, ["skill", "inject", "--names", "alpha", "--max-bytes", "40", "--root-dir", str(root)])
    assert rc == 0
    assert out == "## Injected Dynamic Skil\n... [TRUNCATED]\n"


def test_skill_get_emits_non_ascii_unescaped(capsys: pytest.CaptureFixture[str], isolated_env: Path) -> None:
    root = isolated_env / "skills"
    path = make_skill(root, "viet", "---\nname: viet\ndescription: Tiếng Việt\n---\nNội dung\n")

    rc, out, err = run(capsys, ["skill", "get", "--name", "viet", "--root-dir", str(root)])
    assert rc == 0
    assert err == ""
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert out == (
        "{\n"
        '  "name": "viet",\n'
        '  "description": "Tiếng Việt",\n'
        '  "instructions": "Nội dung",\n'
        f'  "path": {json.dumps(str(path.resolve()), ensure_ascii=False)},\n'
        f'  "sha256": "{digest}"\n'
        "}\n"
    )


def test_skill_inject_splits_on_commas_without_spaces(capsys: pytest.CaptureFixture[str], isolated_env: Path) -> None:
    root = isolated_env / "skills"
    make_skill(root, "beta", "Beta body only\n")
    make_skill(root, "alpha", ALPHA_TEXT)

    rc, out, _ = run(capsys, ["skill", "inject", "--names", "beta,alpha", "--root-dir", str(root)])
    assert rc == 0
    assert out == (
        "## Injected Dynamic Skills\n\n"
        "### Skill: beta\n**Description:** \n\nBeta body only\n\n\n---\n\n"
        "### Skill: alpha\n**Description:** Alpha skill\n\n# Alpha\nDo alpha things.\n"
    )


def test_unknown_skill_action_writes_stderr_and_returns_1(capsys: pytest.CaptureFixture[str], isolated_env: Path) -> None:
    rc = cmd_skill(
        argparse.Namespace(
            skill_action="bogus",
            root_dir=str(isolated_env),
            name=None,
            names=None,
            max_bytes=3072,
        )
    )
    captured = capsys.readouterr()
    assert rc == 1
    assert captured.out == ""
    assert captured.err == "Unknown skill action.\n"
