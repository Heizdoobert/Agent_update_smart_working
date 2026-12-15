"""Lexical tokenizer and rank-fusion constant shared by memory and skill search."""

from __future__ import annotations

import re

RRF_K = 60  # standard reciprocal-rank-fusion constant; keeps memory and skill rankings fusable


def tokenize(text: str) -> list[str]:
    """Lowercase unicode word tokens (the BM25 fallback tokenizer)."""
    return re.findall(r"\w+", text.lower(), re.UNICODE)
