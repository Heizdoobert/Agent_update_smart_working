"""Dynamic Skill Registry with filesystem whitelisting, safe frontmatter parsing,
and hybrid (keyword + vector) skill discovery backed by a content-hash cache.

Zero-dependency: the vector branch is optional. When an ``embedder`` is not
supplied (or fails), search degrades to pure BM25/keyword ranking without
crashing. All state needed for incremental rescans (parsed definitions,
content hashes, and 384-dim embeddings) is kept in-memory and keyed so that a
rescan only re-reads / re-parses / re-embeds a skill file when its content
hash actually changed or the file was added/removed.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from agent_system.core.truncator import ContextBudget, StructuralTruncator

# RRF constant, identical to the SemanticMemory hybrid search (k=60) so the two
# ranking surfaces fuse consistently.
_RRF_K = 60
# How many leading characters of ``instructions`` participate in the searchable
# representation (catches terms that live in the skill body, not just metadata).
_INSTRUCTIONS_SNIPPET_CHARS = 200


@dataclass
class SkillDefinition:
    name: str
    description: str
    instructions: str
    path: str
    sha256: str
    tags: list[str] = field(default_factory=list)
    parameters: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


def parse_markdown_frontmatter(content: str) -> tuple[dict[str, Any], str]:
    """Parse YAML-like frontmatter delimited by --- lines at start of file."""
    lines = content.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, content

    frontmatter_lines = []
    body_start_idx = -1
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            body_start_idx = i + 1
            break
        frontmatter_lines.append(lines[i])

    if body_start_idx == -1:
        return {}, content

    metadata: dict[str, Any] = {}
    current_key: str | None = None

    for line in frontmatter_lines:
        raw = line.strip()
        if not raw or raw.startswith("#"):
            continue

        if ":" in raw:
            key, val = raw.split(":", 1)
            key = key.strip()
            val = val.strip()
            current_key = key
            if not val:
                metadata[key] = []
            elif val.startswith("[") and val.endswith("]"):
                # Simple list parse
                items = [x.strip().strip("'\"") for x in val[1:-1].split(",") if x.strip()]
                metadata[key] = items
            else:
                metadata[key] = val.strip("'\"")
        elif raw.startswith("- ") and current_key and isinstance(metadata.get(current_key), list):
            metadata[current_key].append(raw[2:].strip().strip("'\""))

    body = "\n".join(lines[body_start_idx:]).strip()
    return metadata, body


def _tokenize(text: str) -> list[str]:
    """Lowercase unicode word tokens, matching the BM25 fallback tokenizer."""
    return re.findall(r"\w+", text.lower(), re.UNICODE)


class SkillRegistry:
    """Safe dynamic skill repository preventing unauthorized file access and injection.

    Public API (unchanged): ``register_skill_file``, ``scan_directory``,
    ``get_skill``, ``list_skills``, ``build_skill_context``. New in this
    revision: content-hash incremental caching and ``search_skills`` (hybrid).
    """

    def __init__(self, allowed_roots: list[str | Path] | None = None):
        self.allowed_roots = [
            Path(r).resolve() for r in (allowed_roots or [Path.cwd()])
        ]
        self._skills: dict[str, SkillDefinition] = {}
        # Incremental-scan cache: path -> {stat, sha256, name}.
        self._file_meta: dict[str, dict[str, Any]] = {}
        # Vector cache: path -> (sha256, vector). Reused across searches until
        # the backing file's content hash changes.
        self._vec_cache: dict[str, tuple[str, list[float]]] = {}

    def _is_path_whitelisted(self, path: Path) -> bool:
        resolved = path.resolve()
        for root in self.allowed_roots:
            try:
                resolved.relative_to(root)
                return True
            except ValueError:
                continue
        return False

    def register_skill_file(self, skill_path: str | Path) -> SkillDefinition:
        p = Path(skill_path).resolve()
        if not self._is_path_whitelisted(p):
            raise PermissionError(
                f"Security violation: skill path '{p}' is outside whitelisted directories: {self.allowed_roots}"
            )

        if not p.is_file():
            raise FileNotFoundError(f"Skill file not found: {p}")

        key = str(p)

        # Fast path: unchanged content (stable mtime+size) -> reuse cached def.
        try:
            st = p.stat()
        except OSError as exc:  # pragma: no cover - race/permission edge
            raise FileNotFoundError(f"Skill file not readable: {p}") from exc
        stat_sig = (st.st_mtime_ns, st.st_size)
        meta = self._file_meta.get(key)
        if meta is not None and meta.get("stat") == stat_sig:
            cached = self._skills.get(meta.get("name", ""))
            if cached is not None:
                return cached

        content = p.read_text(encoding="utf-8")
        sha256 = hashlib.sha256(content.encode("utf-8")).hexdigest()

        # Content byte-identical (hash matches) even though stat changed
        # (e.g. ``touch``): keep the parsed definition, only refresh the stat.
        if meta is not None and meta.get("sha256") == sha256:
            name = meta.get("name", "")
            cached = self._skills.get(name)
            if cached is not None:
                self._file_meta[key] = {"stat": stat_sig, "sha256": sha256, "name": name}
                return cached

        fm, body = parse_markdown_frontmatter(content)
        name = fm.get("name") or p.parent.name
        description = fm.get("description") or ""

        if not name:
            raise ValueError(f"Skill file '{p}' must define a 'name' in frontmatter or directory.")

        raw_tags = fm.get("tags")
        skill = SkillDefinition(
            name=name,
            description=description,
            instructions=body,
            path=key,
            sha256=sha256,
            tags=cast("list[str]", raw_tags) if isinstance(raw_tags, list) else [],
            parameters=fm.get("parameters", {}),
            metadata=fm,
        )

        self._skills[name] = skill
        self._file_meta[key] = {"stat": stat_sig, "sha256": sha256, "name": name}
        # Content changed -> any cached embedding for this path is now stale.
        self._vec_cache.pop(key, None)
        return skill

    def scan_directory(self, dir_path: str | Path) -> int:
        p = Path(dir_path).resolve()
        if not self._is_path_whitelisted(p):
            raise PermissionError(f"Directory '{p}' is not within whitelisted roots.")

        discovered: set[str] = set()
        count = 0
        for skill_file in p.rglob("SKILL.md"):
            self.register_skill_file(skill_file)
            discovered.add(str(skill_file.resolve()))
            count += 1

        self._prune_stale(discovered)
        return count

    def _prune_stale(self, discovered: set[str]) -> None:
        """Drop cached skills whose backing file was removed since last scan."""
        stale = [path for path in self._file_meta if path not in discovered]
        for path in stale:
            meta = self._file_meta.pop(path, None)
            self._vec_cache.pop(path, None)
            if not meta:
                continue
            name = meta.get("name", "")
            skill = self._skills.get(name)
            if skill is not None and skill.path == path:
                self._skills.pop(name, None)

    def get_skill(self, name: str) -> SkillDefinition | None:
        return self._skills.get(name)

    def list_skills(self) -> list[str]:
        return sorted(self._skills.keys())

    # ── Hybrid skill discovery ────────────────────────────────────────────

    @staticmethod
    def _repr_text(skill: SkillDefinition) -> str:
        """Searchable text: name + description + tags + first 200 chars of body."""
        parts = [skill.name, skill.description]
        if skill.tags:
            parts.append(" ".join(skill.tags))
        if skill.instructions:
            parts.append(skill.instructions[:_INSTRUCTIONS_SNIPPET_CHARS])
        return " ".join(p for p in parts if p)

    @staticmethod
    def _keyword_rank(
        skills: list[SkillDefinition], query: str
    ) -> list[tuple[str, float]]:
        """BM25 over the small in-memory skill corpus (keyword branch)."""
        qterms = _tokenize(query)
        if not qterms or not skills:
            return []

        docs = [(s.name, _tokenize(SkillRegistry._repr_text(s))) for s in skills]
        doc_count = len(docs)
        if doc_count == 0:
            return []
        lengths = [len(toks) for _, toks in docs]
        avgdl = sum(lengths) / doc_count if doc_count else 0.0

        df: Counter[str] = Counter()
        for _, toks in docs:
            for term in set(toks):
                df[term] += 1

        k1, b = 1.5, 0.75
        scored: list[tuple[str, float]] = []
        for name, toks in docs:
            tf = Counter(toks)
            dl = len(toks)
            score = 0.0
            for term in qterms:
                f = tf.get(term, 0)
                if f == 0:
                    continue
                d = df.get(term, 0)
                idf = math.log((doc_count - d + 0.5) / (d + 0.5) + 1.0)
                denom = f + k1 * (1 - b + b * (dl / max(1.0, avgdl)))
                score += idf * (f * (k1 + 1)) / denom
            if score > 0.0:
                scored.append((name, score))
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored

    def _cached_vector(self, skill: SkillDefinition, embedder: Any) -> list[float] | None:
        """Embed the skill's repr text, reusing the cache until the hash changes."""
        hit = self._vec_cache.get(skill.path)
        if hit is not None and hit[0] == skill.sha256:
            return hit[1]
        vecs = embedder.embed([self._repr_text(skill)])
        if not vecs:
            return None
        vec = vecs[0]
        self._vec_cache[skill.path] = (skill.sha256, vec)
        return cast("list[float]", vec)

    def _vector_rank(
        self, skills: list[SkillDefinition], query: str, embedder: Any
    ) -> list[tuple[str, float]]:
        """Cosine-similarity branch; returns [] when the embedder is unavailable."""
        if embedder is None:
            return []
        try:
            qv = embedder.embed([query], query=True)
        except Exception:  # pragma: no cover - embedder failures degrade to keyword
            return []
        if not qv:
            return []

        scored: list[tuple[str, float]] = []
        for skill in skills:
            try:
                vec = self._cached_vector(skill, embedder)
                if vec is None:
                    continue
                sim = float(embedder.cosine(qv[0], vec))
            except Exception:  # pragma: no cover - graceful per-skill degradation
                continue
            if sim > 0.0:
                scored.append((skill.name, sim))
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored

    def search_skills(
        self, query: str, top_k: int = 5, embedder: Any = None
    ) -> list[SkillDefinition]:
        """Hybrid skill discovery: keyword (BM25) + vector cosine, fused with RRF.

        ``embedder`` may be any object exposing ``embed(texts, query=False)``
        and ``cosine(a, b)`` (e.g. :mod:`agent_system.memory.embedder`). When it
        is ``None`` or fails, search degrades to 100% keyword ranking.
        """
        skills = list(self._skills.values())
        if not skills or not query.strip():
            return []

        kw_ranked = self._keyword_rank(skills, query)
        vec_ranked = self._vector_rank(skills, query, embedder)

        by_name = {s.name: s for s in skills}
        fused: dict[str, float] = {}
        for rank, (name, _score) in enumerate(kw_ranked, start=1):
            fused[name] = fused.get(name, 0.0) + 1.0 / (_RRF_K + rank)
        for rank, (name, _score) in enumerate(vec_ranked, start=1):
            fused[name] = fused.get(name, 0.0) + 1.0 / (_RRF_K + rank)

        ordered = sorted(fused.items(), key=lambda x: x[1], reverse=True)[:top_k]
        results: list[SkillDefinition] = []
        for name, _score in ordered:
            skill = by_name.get(name)
            if skill is not None:
                results.append(skill)
        return results

    def build_skill_context(
        self, skill_names: list[str], max_bytes: int = ContextBudget.SCRATCHPAD_STEP_BYTES
    ) -> str:
        """Construct a markdown context block for prompt injection.

        Default budget is :data:`ContextBudget.SCRATCHPAD_STEP_BYTES` (16KB) so
        complex skills are not truncated mid-body when injected into a 256k
        model or a Claude sub-agent.
        """
        sections: list[str] = []
        for name in skill_names:
            skill = self.get_skill(name)
            if not skill:
                continue
            section = f"### Skill: {skill.name}\n**Description:** {skill.description}\n\n{skill.instructions}"
            sections.append(section)

        combined = "\n\n---\n\n".join(sections)
        if not combined:
            return ""

        header = "## Injected Dynamic Skills\n\n"
        payload = header + combined
        return StructuralTruncator.truncate_text(payload, max_bytes=max_bytes)
