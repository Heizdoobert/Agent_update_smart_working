"""Optional local text embeddings. Returns None when fastembed is absent, so the core stays zero-dependency."""

from __future__ import annotations

import os
import struct

MODEL = "snowflake/snowflake-arctic-embed-xs"  # 384-dim, ~90MB ONNX, local CPU
_model = None
_unavailable = False


QUERY_PREFIX = "Represent this sentence for searching relevant passages: "  # required by arctic-embed for queries

try:  # numpy accelerates cosine over many vectors; pure-Python fallback keeps zero-dependency
    import numpy as _np
except Exception:  # pragma: no cover - environment dependent
    _np = None


def embed(texts: list[str], query: bool = False) -> list[list[float]] | None:
    """Embed texts (query=True for search queries), or None if embeddings are disabled or fastembed is missing."""
    global _model, _unavailable
    if _unavailable or os.environ.get("AGENT_SYSTEM_NO_EMBED") == "1":
        return None
    if _model is None:
        try:
            from fastembed import TextEmbedding

            _model = TextEmbedding(MODEL)
        except Exception:
            _unavailable = True
            return None
    prefix = QUERY_PREFIX if query else ""
    return [v.tolist() for v in _model.embed([prefix + str(t) for t in texts])]


def pack(vec: list[float]) -> bytes:
    """Serialize a float32 vector to bytes via the stdlib `struct` module (no external deps)."""
    return struct.pack(f"<{len(vec)}f", *vec)


def unpack(blob: bytes) -> list[float]:
    count = len(blob) // 4
    return list(struct.unpack(f"<{count}f", blob))


def cosine(a: list[float], b: list[float]) -> float:
    """Cosine similarity: numpy dot over float32 when available, else Pure-Python (zero-dependency fallback)."""
    if _np is not None:
        try:
            return float(_np.dot(_np.asarray(a, dtype=_np.float32), _np.asarray(b, dtype=_np.float32)))
        except (TypeError, ValueError):
            pass
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return dot / (na * nb) if na and nb else 0.0
