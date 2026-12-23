"""Exact-output killers for skills.registry (mutation round 3).

Each test pins one observable branch: frontmatter parsing, whitelist checks on
real temporary directories, stat/sha256 cache invalidation, tag parsing,
keyword (BM25) and vector ranking, RRF fusion and match thresholds.
"""

from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path

import pytest

from agent_system.skills.registry import (
    SkillDefinition,
    SkillRegistry,
    parse_markdown_frontmatter,
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


class FakeEmbedder:
    """Deterministic EmbedderProtocol: vector = [count('alpha'), count('beta')]."""

    def __init__(self) -> None:
        self.embed_calls: list[tuple[list[str], bool]] = []

    def embed(self, texts: list[str], query: bool = False) -> list[list[float]] | None:
        self.embed_calls.append((list(texts), query))
        return [[float(t.lower().count("alpha")), float(t.lower().count("beta"))] for t in texts]

    def cosine(self, a: list[float], b: list[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b, strict=True))
        na = math.sqrt(sum(x * x for x in a))
        nb = math.sqrt(sum(y * y for y in b))
        if na == 0.0 or nb == 0.0:
            return 0.0
        return dot / (na * nb)


def _skill(name: str, description: str = "", instructions: str = "", tags: list[str] | None = None) -> SkillDefinition:
    return SkillDefinition(
        name=name,
        description=description,
        instructions=instructions,
        path=f"/virtual/{name}/SKILL.md",
        sha256="x",
        tags=tags or [],
    )


# ── parse_markdown_frontmatter ────────────────────────────────────────────


def test_no_frontmatter_returns_content_untouched() -> None:
    text = "  # Title\nbody\n"
    assert parse_markdown_frontmatter(text) == ({}, text)


def test_opening_marker_with_trailing_space_is_accepted() -> None:
    meta, body = parse_markdown_frontmatter("---  \nname: a\n---\nbody")
    assert meta == {"name": "a"}
    assert body == "body"


def test_unclosed_frontmatter_returns_whole_content() -> None:
    text = "---\nname: a\nbody"
    assert parse_markdown_frontmatter(text) == ({}, text)


def test_body_is_stripped_and_rejoined_after_closing_marker() -> None:
    meta, body = parse_markdown_frontmatter("---\nname: a\n---\n\n  first\n\nsecond\n\n")
    assert meta == {"name": "a"}
    assert body == "first\n\nsecond"


def test_comment_and_blank_lines_are_skipped() -> None:
    meta, _ = parse_markdown_frontmatter("---\n# name: evil\n\nname: good\n---\n")
    assert meta == {"name": "good"}


def test_quotes_are_stripped_from_scalar_values() -> None:
    meta, _ = parse_markdown_frontmatter("---\nname: \"dq\"\ndescription: 'sq'\nplain: bare\n---\n")
    assert meta == {"name": "dq", "description": "sq", "plain": "bare"}


def test_value_keeps_colons_after_first_split() -> None:
    meta, _ = parse_markdown_frontmatter("---\nurl: http://x:80/a\n---\n")
    assert meta == {"url": "http://x:80/a"}


def test_inline_list_splits_strips_and_drops_empty_items() -> None:
    meta, _ = parse_markdown_frontmatter("---\ntags: [a, 'b', \"c\", , ]\n---\n")
    assert meta == {"tags": ["a", "b", "c"]}


def test_empty_value_starts_list_filled_by_dash_items() -> None:
    meta, _ = parse_markdown_frontmatter("---\ntags:\n  - one\n  - 'two'\n  - \"three\"\n---\n")
    assert meta == {"tags": ["one", "two", "three"]}


def test_dash_items_append_to_existing_inline_list() -> None:
    meta, _ = parse_markdown_frontmatter("---\ntags: [a]\n- b\n---\n")
    assert meta == {"tags": ["a", "b"]}


def test_dash_item_under_scalar_key_is_ignored() -> None:
    meta, _ = parse_markdown_frontmatter("---\nname: x\n- y\n---\n")
    assert meta == {"name": "x"}


def test_dash_item_before_any_key_is_ignored() -> None:
    meta, _ = parse_markdown_frontmatter("---\n- y\nname: x\n---\n")
    assert meta == {"name": "x"}


def test_line_without_colon_and_not_dash_item_is_ignored() -> None:
    meta, _ = parse_markdown_frontmatter("---\nnoise line\n-nodash\nname: x\n---\n")
    assert meta == {"name": "x"}


def test_new_key_resets_list_target() -> None:
    meta, _ = parse_markdown_frontmatter("---\ntags:\n- a\nother: v\n- b\n---\n")
    assert meta == {"tags": ["a"], "other": "v"}


# ── register_skill_file: whitelist and filesystem contract ────────────────


def test_outside_root_raises_exact_security_message(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = _write(tmp_path / "other" / "SKILL.md", "---\nname: o\n---\n")
    reg = SkillRegistry([allowed])
    with pytest.raises(PermissionError) as exc:
        reg.register_skill_file(outside)
    assert str(exc.value) == (
        f"Security violation: skill path '{outside.resolve()}' is outside whitelisted directories: "
        f"{[allowed.resolve()]}"
    )


def test_dotdot_escape_is_resolved_before_whitelist_check(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    _write(tmp_path / "secret" / "SKILL.md", "---\nname: s\n---\n")
    reg = SkillRegistry([allowed])
    with pytest.raises(PermissionError):
        reg.register_skill_file(allowed / ".." / "secret" / "SKILL.md")


def test_sibling_prefix_directory_is_not_within_root(tmp_path: Path) -> None:
    allowed = tmp_path / "skills"
    sibling = tmp_path / "skills_evil"
    allowed.mkdir()
    target = _write(sibling / "SKILL.md", "---\nname: e\n---\n")
    with pytest.raises(PermissionError):
        SkillRegistry([allowed]).register_skill_file(target)


def test_missing_file_raises_exact_not_found_message(tmp_path: Path) -> None:
    reg = SkillRegistry([tmp_path])
    missing = tmp_path / "nope" / "SKILL.md"
    with pytest.raises(FileNotFoundError) as exc:
        reg.register_skill_file(missing)
    assert str(exc.value) == f"Skill file not found: {missing.resolve()}"


def test_directory_passed_as_skill_file_is_not_found(tmp_path: Path) -> None:
    (tmp_path / "dir").mkdir()
    with pytest.raises(FileNotFoundError):
        SkillRegistry([tmp_path]).register_skill_file(tmp_path / "dir")


def test_fields_are_populated_exactly(tmp_path: Path) -> None:
    content = "---\nname: alpha-skill\ndescription: Does alpha\ntags: [x, y]\n---\nBody line\n"
    path = _write(tmp_path / "whatever" / "SKILL.md", content)
    skill = SkillRegistry([tmp_path]).register_skill_file(path)
    assert skill.name == "alpha-skill"
    assert skill.description == "Does alpha"
    assert skill.instructions == "Body line"
    assert skill.path == str(path.resolve())
    assert skill.sha256 == hashlib.sha256(content.encode("utf-8")).hexdigest()
    assert skill.tags == ["x", "y"]
    assert skill.parameters == {}
    assert skill.metadata == {"name": "alpha-skill", "description": "Does alpha", "tags": ["x", "y"]}


def test_name_falls_back_to_parent_directory(tmp_path: Path) -> None:
    path = _write(tmp_path / "dir-name" / "SKILL.md", "---\ndescription: d\n---\nb")
    skill = SkillRegistry([tmp_path]).register_skill_file(path)
    assert skill.name == "dir-name"
    assert skill.description == "d"


def test_empty_name_value_falls_back_to_directory(tmp_path: Path) -> None:
    path = _write(tmp_path / "fallback" / "SKILL.md", "---\nname:\n---\nb")
    assert SkillRegistry([tmp_path]).register_skill_file(path).name == "fallback"


def test_missing_description_defaults_to_empty_string(tmp_path: Path) -> None:
    path = _write(tmp_path / "nodesc" / "SKILL.md", "---\nname: n\n---\nb")
    assert SkillRegistry([tmp_path]).register_skill_file(path).description == ""


# ── tag parsing through the registry ──────────────────────────────────────


def test_scalar_tags_value_is_not_a_list(tmp_path: Path) -> None:
    path = _write(tmp_path / "t1" / "SKILL.md", "---\nname: t1\ntags: solo\n---\nb")
    assert SkillRegistry([tmp_path]).register_skill_file(path).tags == []


def test_absent_tags_is_empty_list(tmp_path: Path) -> None:
    path = _write(tmp_path / "t2" / "SKILL.md", "---\nname: t2\n---\nb")
    assert SkillRegistry([tmp_path]).register_skill_file(path).tags == []


def test_dash_style_tags_are_parsed(tmp_path: Path) -> None:
    path = _write(tmp_path / "t3" / "SKILL.md", "---\nname: t3\ntags:\n  - review\n  - 'quality'\n---\nb")
    assert SkillRegistry([tmp_path]).register_skill_file(path).tags == ["review", "quality"]


def test_no_frontmatter_file_uses_directory_name_and_empty_body(tmp_path: Path) -> None:
    path = _write(tmp_path / "plain" / "SKILL.md", "just text")
    skill = SkillRegistry([tmp_path]).register_skill_file(path)
    assert skill.name == "plain"
    assert skill.instructions == "just text"
    assert skill.metadata == {}


# ── stat / sha256 cache invalidation ──────────────────────────────────────


def test_same_stat_returns_identical_cached_object(tmp_path: Path) -> None:
    path = _write(tmp_path / "c1" / "SKILL.md", "---\nname: c1\n---\nv1")
    reg = SkillRegistry([tmp_path])
    first = reg.register_skill_file(path)
    assert reg.register_skill_file(path) is first


def test_touch_without_content_change_keeps_definition_and_refreshes_stat(tmp_path: Path) -> None:
    path = _write(tmp_path / "c2" / "SKILL.md", "---\nname: c2\n---\nv1")
    reg = SkillRegistry([tmp_path])
    first = reg.register_skill_file(path)
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    again = reg.register_skill_file(path)
    assert again is first
    new_stat = path.stat()
    meta = reg._file_meta[str(path.resolve())]
    assert meta["stat"] == (new_stat.st_mtime_ns, new_stat.st_size)
    assert meta["sha256"] == first.sha256
    assert meta["name"] == "c2"


def test_content_change_with_same_stat_signature_is_served_from_cache(tmp_path: Path) -> None:
    path = _write(tmp_path / "c3" / "SKILL.md", "---\nname: c3\n---\nAAAA")
    reg = SkillRegistry([tmp_path])
    first = reg.register_skill_file(path)
    st = path.stat()
    path.write_text("---\nname: c3\n---\nBBBB", encoding="utf-8", newline="\n")
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert path.stat().st_size == st.st_size
    assert reg.register_skill_file(path) is first
    assert first.instructions == "AAAA"


def test_content_change_with_new_size_reparses_and_drops_vector(tmp_path: Path) -> None:
    path = _write(tmp_path / "c4" / "SKILL.md", "---\nname: c4\n---\nold")
    reg = SkillRegistry([tmp_path])
    reg.register_skill_file(path)
    key = str(path.resolve())
    reg._vec_cache[key] = ("stale", [1.0])
    path.write_text("---\nname: c4\n---\nmuch longer new body", encoding="utf-8", newline="\n")
    updated = reg.register_skill_file(path)
    assert updated.instructions == "much longer new body"
    assert updated.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert key not in reg._vec_cache
    assert reg.get_skill("c4") is updated


# ── scan_directory ────────────────────────────────────────────────────────


def test_scan_counts_nested_skill_files_only(tmp_path: Path) -> None:
    _write(tmp_path / "a" / "SKILL.md", "---\nname: a\n---\n")
    _write(tmp_path / "a" / "deep" / "b" / "SKILL.md", "---\nname: b\n---\n")
    _write(tmp_path / "a" / "README.md", "not a skill")
    reg = SkillRegistry([tmp_path])
    assert reg.scan_directory(tmp_path) == 2
    assert reg.list_skills() == ["a", "b"]


def test_scan_outside_roots_raises_exact_message(tmp_path: Path) -> None:
    allowed = tmp_path / "root"
    other = tmp_path / "elsewhere"
    allowed.mkdir()
    other.mkdir()
    with pytest.raises(PermissionError) as exc:
        SkillRegistry([allowed]).scan_directory(other)
    assert str(exc.value) == f"Directory '{other.resolve()}' is not within whitelisted roots."


def test_rescan_prunes_removed_skill_and_its_vector(tmp_path: Path) -> None:
    keep = _write(tmp_path / "keep" / "SKILL.md", "---\nname: keep\n---\n")
    gone = _write(tmp_path / "gone" / "SKILL.md", "---\nname: gone\n---\n")
    reg = SkillRegistry([tmp_path])
    assert reg.scan_directory(tmp_path) == 2
    reg._vec_cache[str(gone.resolve())] = ("h", [1.0])
    gone.unlink()
    assert reg.scan_directory(tmp_path) == 1
    assert reg.list_skills() == ["keep"]
    assert reg.get_skill("gone") is None
    assert str(gone.resolve()) not in reg._file_meta
    assert str(gone.resolve()) not in reg._vec_cache
    assert str(keep.resolve()) in reg._file_meta


def test_list_skills_is_sorted_and_get_missing_is_none(tmp_path: Path) -> None:
    _write(tmp_path / "zed" / "SKILL.md", "---\nname: zed\n---\n")
    _write(tmp_path / "amy" / "SKILL.md", "---\nname: amy\n---\n")
    reg = SkillRegistry([tmp_path])
    reg.scan_directory(tmp_path)
    assert reg.list_skills() == ["amy", "zed"]
    assert reg.get_skill("nobody") is None


# ── searchable representation ─────────────────────────────────────────────


def test_repr_text_joins_name_description_tags_and_body_snippet() -> None:
    s = _skill("nm", "desc", "body text", ["t1", "t2"])
    assert SkillRegistry._repr_text(s) == "nm desc t1 t2 body text"


def test_repr_text_skips_empty_parts_without_double_spaces() -> None:
    assert SkillRegistry._repr_text(_skill("only")) == "only"


def test_repr_text_clips_body_to_200_characters() -> None:
    body = "a" * 199 + "b" + "CUT"
    text = SkillRegistry._repr_text(_skill("n", "", body))
    assert text == "n " + "a" * 199 + "b"


# ── keyword (BM25) rank ───────────────────────────────────────────────────


def test_keyword_rank_empty_query_or_corpus_returns_empty() -> None:
    assert SkillRegistry._keyword_rank([_skill("alpha")], "   ") == []
    assert SkillRegistry._keyword_rank([], "alpha") == []


def test_keyword_rank_excludes_non_matching_and_scores_exactly() -> None:
    a = _skill("alpha one")  # tokens: alpha, one (dl=2)
    b = _skill("two three four five six")  # dl=5, no query term
    ranked = SkillRegistry._keyword_rank([a, b], "alpha")
    assert [name for name, _ in ranked] == ["alpha one"]
    # N=2, df=1 -> idf=ln(2); avgdl=3.5; denom=1+1.5*(0.25+0.75*2/3.5)
    expected = math.log(2) * 2.5 / (1 + 1.5 * (0.25 + 0.75 * 2 / 3.5))
    assert ranked[0][1] == pytest.approx(expected, rel=1e-12)


def test_keyword_rank_sorts_by_score_descending() -> None:
    strong = _skill("alpha alpha beta")
    weak = _skill("alpha gamma delta epsilon")
    ranked = SkillRegistry._keyword_rank([weak, strong], "alpha")
    assert [name for name, _ in ranked] == ["alpha alpha beta", "alpha gamma delta epsilon"]
    assert ranked[0][1] > ranked[1][1] > 0.0


def test_keyword_rank_ignores_terms_that_are_only_in_body_beyond_snippet() -> None:
    late = _skill("n", "", "x" * 250 + " zeta")
    assert SkillRegistry._keyword_rank([late], "zeta") == []


def test_keyword_rank_finds_term_in_first_200_body_chars() -> None:
    early = _skill("n", "", "zeta " + "x" * 50)
    assert [name for name, _ in SkillRegistry._keyword_rank([early], "zeta")] == ["n"]


# ── vector rank and embedder caching ──────────────────────────────────────


def test_vector_rank_without_embedder_is_empty() -> None:
    reg = SkillRegistry([Path.cwd()])
    assert reg._vector_rank([_skill("alpha")], "alpha", None) == []


def test_vector_rank_query_embedding_failure_or_empty_is_empty() -> None:
    class Empty(FakeEmbedder):
        def embed(self, texts: list[str], query: bool = False) -> list[list[float]] | None:
            return None

    class Raises(FakeEmbedder):
        def embed(self, texts: list[str], query: bool = False) -> list[list[float]] | None:
            raise RuntimeError("down")

    reg = SkillRegistry([Path.cwd()])
    skills = [_skill("alpha")]
    assert reg._vector_rank(skills, "alpha", Empty()) == []
    assert reg._vector_rank(skills, "alpha", Raises()) == []


def test_vector_rank_drops_zero_and_negative_similarity_and_sorts() -> None:
    sims = {"pos": 0.5, "zero": 0.0, "neg": -0.3, "top": 0.9}

    class Scripted(FakeEmbedder):
        def embed(self, texts: list[str], query: bool = False) -> list[list[float]] | None:
            if query:
                return [[1.0]]
            return [[sims[texts[0]]]]

        def cosine(self, a: list[float], b: list[float]) -> float:
            return a[0] * b[0]

    reg = SkillRegistry([Path.cwd()])
    skills = [_skill("pos"), _skill("zero"), _skill("neg"), _skill("top")]
    assert reg._vector_rank(skills, "q", Scripted()) == [("top", 0.9), ("pos", 0.5)]


def test_vector_rank_skips_skill_whose_embedding_is_unavailable() -> None:
    class PartialNone(FakeEmbedder):
        def embed(self, texts: list[str], query: bool = False) -> list[list[float]] | None:
            if query:
                return [[1.0, 0.0]]
            return None

    reg = SkillRegistry([Path.cwd()])
    assert reg._vector_rank([_skill("alpha")], "alpha", PartialNone()) == []


def test_vector_cache_reuses_embedding_until_sha_changes() -> None:
    emb = FakeEmbedder()
    reg = SkillRegistry([Path.cwd()])
    s = _skill("alpha")
    s.sha256 = "h1"
    reg._cached_vector(s, emb)
    reg._cached_vector(s, emb)
    assert len(emb.embed_calls) == 1
    assert emb.embed_calls[0] == (["alpha"], False)
    s.sha256 = "h2"
    reg._cached_vector(s, emb)
    assert len(emb.embed_calls) == 2
    assert reg._vec_cache[s.path] == ("h2", [1.0, 0.0])


def test_cached_vector_returns_none_for_empty_embedding() -> None:
    class Nothing(FakeEmbedder):
        def embed(self, texts: list[str], query: bool = False) -> list[list[float]] | None:
            return []

    assert SkillRegistry([Path.cwd()])._cached_vector(_skill("alpha"), Nothing()) is None


def test_query_embedding_uses_query_side_flag() -> None:
    emb = FakeEmbedder()
    reg = SkillRegistry([Path.cwd()])
    reg._vector_rank([_skill("alpha")], "alpha beta", emb)
    assert emb.embed_calls[0] == (["alpha beta"], True)
    assert emb.embed_calls[1] == (["alpha"], False)


# ── hybrid search: RRF fusion and top_k ───────────────────────────────────


def _registry_with(skills: list[SkillDefinition]) -> SkillRegistry:
    reg = SkillRegistry([Path.cwd()])
    for s in skills:
        reg._skills[s.name] = s
    return reg


def test_search_empty_query_or_no_skills_returns_empty() -> None:
    reg = _registry_with([_skill("alpha")])
    assert reg.search_skills("   ") == []
    assert SkillRegistry([Path.cwd()]).search_skills("alpha", embedder=FakeEmbedder()) == []


def test_search_top_k_truncates_fused_results() -> None:
    reg = _registry_with([_skill("alpha one"), _skill("alpha two"), _skill("alpha three")])
    assert len(reg.search_skills("alpha", top_k=2)) == 2
    assert len(reg.search_skills("alpha", top_k=5)) == 3


def test_search_keyword_only_orders_by_bm25() -> None:
    reg = _registry_with([_skill("alpha gamma delta"), _skill("alpha alpha beta")])
    names = [s.name for s in reg.search_skills("alpha")]
    assert names == ["alpha alpha beta", "alpha gamma delta"]


def test_rrf_fusion_prefers_skill_found_by_both_branches() -> None:
    # Keyword: "a" ranks 1, "b alpha" ranks 2. Vector: only "b alpha" has
    # positive similarity. Fused: b = 1/62 + 1/61 > a = 1/61 -> b first.
    class VectorOnlyB(FakeEmbedder):
        def embed(self, texts: list[str], query: bool = False) -> list[list[float]] | None:
            if query:
                return [[1.0]]
            return [[1.0 if "b alpha" in texts[0] else 0.0]]

        def cosine(self, a: list[float], b: list[float]) -> float:
            return a[0] * b[0]

    a = _skill("a", "", "alpha alpha alpha")
    b = _skill("b alpha", "", "")
    reg = _registry_with([a, b])
    assert [s.name for s in reg.search_skills("alpha", top_k=2, embedder=VectorOnlyB())] == ["b alpha", "a"]


def test_single_branch_hit_still_returned_by_fusion() -> None:
    only_kw = _skill("alpha one", "", "")
    only_vec = _skill("beta two", "", "")
    reg = _registry_with([only_kw, only_vec])

    class Split(FakeEmbedder):
        def embed(self, texts: list[str], query: bool = False) -> list[list[float]] | None:
            if query:
                return [[1.0, 0.0]]
            return [[1.0, 0.0]] if "alpha" in texts[0] else [[0.0, 1.0]]

        def cosine(self, a: list[float], b: list[float]) -> float:
            return 1.0 if b[0] == 1.0 else 0.0

    # Vector ranking: only "alpha one" has positive similarity -> rank 1.
    # Keyword ranking: only "alpha one" matches -> rank 1.
    results = reg.search_skills("alpha", top_k=5, embedder=Split())
    assert [s.name for s in results] == ["alpha one"]


def test_search_with_broken_embedder_degrades_to_keyword() -> None:
    class Broken(FakeEmbedder):
        def embed(self, texts: list[str], query: bool = False) -> list[list[float]] | None:
            raise RuntimeError("boom")

    reg = _registry_with([_skill("alpha one"), _skill("beta two")])
    assert [s.name for s in reg.search_skills("alpha", embedder=Broken())] == ["alpha one"]


# ── build_skill_context ───────────────────────────────────────────────────


def test_build_context_exact_layout_skips_unknown_names() -> None:
    reg = SkillRegistry([Path.cwd()])
    reg._skills["a"] = _skill("a", "da", "body-a")
    reg._skills["b"] = _skill("b", "db", "body-b")
    out = reg.build_skill_context(["a", "missing", "b"])
    assert out == (
        "## Injected Dynamic Skills\n\n"
        "### Skill: a\n**Description:** da\n\nbody-a"
        "\n\n---\n\n"
        "### Skill: b\n**Description:** db\n\nbody-b"
    )


def test_build_context_with_no_known_skills_is_empty_string() -> None:
    assert SkillRegistry([Path.cwd()]).build_skill_context(["nope"]) == ""


def test_build_context_respects_byte_budget_with_marker() -> None:
    reg = SkillRegistry([Path.cwd()])
    reg._skills["big"] = _skill("big", "d", "w" * 500)
    out = reg.build_skill_context(["big"], max_bytes=120)
    assert len(out.encode("utf-8")) <= 120
    assert out.endswith("... [TRUNCATED]")
    assert out.startswith("## Injected Dynamic Skills")
