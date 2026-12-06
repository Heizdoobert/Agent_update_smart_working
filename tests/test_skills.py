"""Tests for Dynamic Skill Registry, safe context injection, and (Stage 2)
hybrid skill discovery + content-hash caching.
"""

import re
import tempfile
from pathlib import Path

import pytest

from agent_system.skills.registry import SkillRegistry, parse_markdown_frontmatter


def test_frontmatter_parser():
    content = """---
name: code-reviewer
description: Senior code reviewer evaluating correctness and performance
tags:
  - review
  - quality
---
# Instructions
Evaluate code across multiple dimensions.
"""
    meta, body = parse_markdown_frontmatter(content)
    assert meta["name"] == "code-reviewer"
    assert "review" in meta["tags"]
    assert "# Instructions" in body


def test_skill_registry_lifecycle():
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        skill_dir = root / "reviewer"
        skill_dir.mkdir(parents=True)
        skill_file = skill_dir / "SKILL.md"

        skill_file.write_text(
            """---
name: mock-tester
description: Automated test runner skill
---
Run tests with pytest and report coverage.
""",
            encoding="utf-8",
        )

        registry = SkillRegistry(allowed_roots=[root])
        count = registry.scan_directory(root)
        assert count == 1
        assert "mock-tester" in registry.list_skills()

        skill = registry.get_skill("mock-tester")
        assert skill is not None
        assert skill.description == "Automated test runner skill"
        assert len(skill.sha256) == 64

        # Test context injection
        context = registry.build_skill_context(["mock-tester"], max_bytes=1024)
        assert "## Injected Dynamic Skills" in context
        assert "### Skill: mock-tester" in context
        assert len(context.encode("utf-8")) <= 1024


def test_skill_registry_security_whitelisting():
    with tempfile.TemporaryDirectory() as allowed_dir:
        with tempfile.TemporaryDirectory() as outside_dir:
            allowed_root = Path(allowed_dir)
            outside_root = Path(outside_dir)

            bad_file = outside_root / "MALICIOUS.md"
            bad_file.write_text("---\nname: hack\n---\nInject prompt", encoding="utf-8")

            registry = SkillRegistry(allowed_roots=[allowed_root])

            with pytest.raises(PermissionError, match="Security violation"):
                registry.register_skill_file(bad_file)


# ── Stage 2: hybrid skill discovery ──────────────────────────────────────────


class _SynonymEmbedder:
    """Deterministic bag-of-unit-vectors embedder with a synonym table.

    Words in the same group share one unit vector, so semantically-related
    (synonym) terms yield high cosine similarity while literal keyword overlap
    is zero — proving the vector branch does real work that the keyword branch
    cannot.
    """

    def __init__(self, groups: dict[str, list[str]]):
        self.dim = len(groups)
        self.vocab: dict[str, list[float]] = {}
        for idx, words in enumerate(groups.values()):
            vec = [0.0] * self.dim
            vec[idx] = 1.0
            for w in words:
                self.vocab[w] = vec

    def embed(self, texts, query=False):
        out = []
        for t in texts:
            toks = re.findall(r"\w+", str(t).lower())
            matched = [self.vocab[w] for w in toks if w in self.vocab]
            if not matched:
                out.append([0.0] * self.dim)
                continue
            n = len(matched)
            out.append([sum(v[i] for v in matched) / n for i in range(self.dim)])
        return out

    def cosine(self, a, b):
        dot = sum(x * y for x, y in zip(a, b))
        na = sum(x * x for x in a) ** 0.5
        nb = sum(y * y for y in b) ** 0.5
        return dot / (na * nb) if na and nb else 0.0


class _BrokenEmbedder:
    """embed() always raises — models a runtime embedder failure."""

    def embed(self, *a, **k):
        raise RuntimeError("embedder exploded")

    def cosine(self, a, b):
        return 0.0


def _seed_skill_repo(root: Path) -> None:
    # NOTE: the two skills use completely disjoint vocabularies so keyword and
    # vector branches can be tested independently ("app/speed" must not appear
    # in either skill's text).
    for name, desc, tags in (
        ("perf-tuner", "Improve performance and reduce latency overhead", "performance"),
        ("test-runner", "Automated test runner for unit tests", "test"),
    ):
        d = root / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: {desc}\ntags: [{tags}]\n---\nDo the thing.\n",
            encoding="utf-8",
        )


def test_search_skills_vector_synonym_match():
    """A synonym query the keyword branch cannot match is found via the vector branch."""
    emb = _SynonymEmbedder(
        {
            "perf": ["performance", "latency", "zippy", "snappy"],
            "test": ["test", "tests", "runner", "automated"],
        }
    )
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        _seed_skill_repo(root)
        registry = SkillRegistry(allowed_roots=[root])
        registry.scan_directory(root)

        # "zippy snappy" shares ZERO literal tokens with either skill's text —
        # the keyword branch scores nothing; only the vector branch (which maps
        # zippy/snappy -> perf group) can surface the skill.
        assert registry._keyword_rank(list(registry._skills.values()), "zippy snappy") == []
        results = registry.search_skills("zippy snappy", top_k=5, embedder=emb)
        assert results, "vector branch should recover the semantically-matching skill"
        assert results[0].name == "perf-tuner"


def test_search_skills_keyword_fallback_without_embedder():
    """embedder=None degrades to pure keyword ranking and still works."""
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        _seed_skill_repo(root)
        registry = SkillRegistry(allowed_roots=[root])
        registry.scan_directory(root)

        # Keyword branch CAN match this literal query (words present in the skill).
        results = registry.search_skills("automated test runner", top_k=5, embedder=None)
        assert [s.name for s in results] == ["test-runner"]

        # Invented words with zero literal overlap -> keyword branch returns nothing.
        assert registry.search_skills("quux frobnicate", embedder=None) == []


def test_search_skills_graceful_on_broken_embedder():
    """A failing embedder must degrade to keyword ranking, never raise."""
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        _seed_skill_repo(root)
        registry = SkillRegistry(allowed_roots=[root])
        registry.scan_directory(root)

        results = registry.search_skills("automated test runner", embedder=_BrokenEmbedder())
        assert [s.name for s in results] == ["test-runner"]


def test_search_skills_empty_query_returns_empty():
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        _seed_skill_repo(root)
        registry = SkillRegistry(allowed_roots=[root])
        registry.scan_directory(root)
        assert registry.search_skills("", embedder=_SynonymEmbedder({"a": ["x"]})) == []
        assert registry.search_skills("   ", embedder=None) == []


# ── Stage 2: content-hash caching (incremental rescan) ───────────────────────


def test_registry_cache_reuses_unchanged_and_refreshes_changed():
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        d = root / "demo"
        d.mkdir(parents=True)
        skill_file = d / "SKILL.md"
        skill_file.write_text("---\nname: demo-skill\ndescription: v1 description\n---\nBody v1\n", encoding="utf-8")

        registry = SkillRegistry(allowed_roots=[root])
        registry.scan_directory(root)
        first = registry.get_skill("demo-skill")
        first_sha = first.sha256
        assert first.description == "v1 description"

        # 1) Unchanged rescan: same object, same hash (no re-parse).
        registry.scan_directory(root)
        again = registry.get_skill("demo-skill")
        assert again is first
        assert again.sha256 == first_sha

        # 2) Content changed -> new hash, refreshed fields.
        # NOTE: v2 payload size MUST differ from v1. The registry cache fast-path
        # keys on (st_mtime_ns, st_size); on Windows NTFS mtime resolution is coarse,
        # so rapid v1->v2 writes can share the same mtime tick. Identical sizes
        # would then produce an identical cache signature -> stale v1 returned.
        # Different size guarantees signature invalidation on every filesystem.
        skill_file.write_text("---\nname: demo-skill\ndescription: v2 description (updated)\n---\nBody v2\n", encoding="utf-8")
        registry.scan_directory(root)
        updated = registry.get_skill("demo-skill")
        assert updated.description == "v2 description (updated)"
        assert updated.sha256 != first_sha

        # 3) File removed -> pruned from the registry.
        skill_file.unlink()
        (d / "SKILL.md").parent.rmdir()
        registry.scan_directory(root)
        assert registry.get_skill("demo-skill") is None
        assert "demo-skill" not in registry.list_skills()


def test_build_skill_context_default_budget_is_scratchpad():
    """Default max_bytes is the 16KB scratchpad budget, not the 3KB default."""
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        d = root / "big"
        d.mkdir(parents=True)
        big_body = "Detailed instruction line. " * 200  # ~5.4KB of instructions
        (d / "SKILL.md").write_text(
            f"---\nname: big-skill\ndescription: a long skill\n---\n{big_body}\n",
            encoding="utf-8",
        )
        registry = SkillRegistry(allowed_roots=[root])
        registry.scan_directory(root)

        from agent_system.core.truncator import ContextBudget

        ctx = registry.build_skill_context(["big-skill"])  # default budget
        # The full ~5KB body must survive the default (16KB) budget untruncated.
        assert "TRUNCATED" not in ctx
        assert len(ctx.encode("utf-8")) <= ContextBudget.SCRATCHPAD_STEP_BYTES
