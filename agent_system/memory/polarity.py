"""Polarity-aware dedup guards for semantic memory.

Near-duplicate embeddings can still carry opposite meaning ("always enable X"
vs "never enable X"). ``_has_polarity_conflict`` detects negation-parity and
antonym flips on diacritic-normalized text so the dedup path does not merge them.
"""

from __future__ import annotations

import re
import unicodedata

# ── Polarity-aware dedup guards (v0.5) ─────────────────────────────────────
# Words/tokens whose presence flips the meaning of a memory. Counting total
# occurrences (not unique tokens) lets "not not" double-negations cancel out.
# Tokens are matched in NORMALIZED ASCII form (diacritics stripped), so the
# lists below are plain ASCII: "đừng" -> "dung", "không" -> "khong", "bật" -> "bat".
_POLARITY_NEGATIONS = frozenset(
    {
        "not", "never", "no", "dont", "cannot", "cant",
        "without", "avoid", "forbid", "instead", "deprecated", "remove", "drop",
        "khong", "dung", "cam", "tranh", "thay",
    }
)
# Multi-word negations that tokenizer splitting would break up — matched as
# lowercase phrases against the normalized text instead.
_POLARITY_NEGATION_PHRASES = ("loai bo", "go bo")
# Antonym pairs (A, B): A on one side + B on the other => semantic conflict.
# Both sides in normalized ASCII form ("bật"/"tắt" -> "bat"/"tat").
_POLARITY_ANTONYM_TOKENS: tuple[tuple[str, str], ...] = (
    ("enable", "disable"),
    ("allow", "deny"),
    ("true", "false"),
    ("include", "exclude"),
    ("always", "never"),
    ("bat", "tat"),
)
_POLARITY_ANTONYM_PHRASES: tuple[tuple[str, str], ...] = (("cho phep", "cam"),)

_TOKEN_RE = re.compile(r"[a-z0-9']+")


def _normalize_ascii(text: str) -> str:
    """Lowercase + strip diacritics (VN/EN accents) so tokenization is stable.

    ``đừng`` -> ``dung``, ``không`` -> ``khong``, ``bật`` -> ``bat``,
    ``cho phép`` -> ``cho phep``. Non-latin characters drop out of the
    token stream entirely.
    """
    decomposed = unicodedata.normalize("NFKD", text.lower())
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    # "đ" (U+0111) does NOT decompose under NFKD (the stroke is part of the
    # base character) — map it explicitly so "đừng" -> "dung" matches the list.
    stripped = stripped.replace("đ", "d")
    # Drop apostrophes so "don't"/"can't" match the ASCII "dont"/"cant" entries.
    return stripped.replace("'", "")


def _has_polarity_conflict(text_a: str, text_b: str) -> bool:
    """Return True when two candidate memories likely mean the OPPOSITE thing.

    Two signals, both computed on normalized (diacritic-free, lowercased) text:

    1. Negation parity — total occurrences of negation words (token list +
       multi-word phrases). If one text has an odd count and the other an even
       count, one of them is asserting the opposite of the other.
    2. Antonym swap — one side uses word A, the other side uses its antonym B
       (e.g. "enable" vs "disable", "bật" vs "tắt", "cho phép" vs "cấm").

    Used as a dedup guard: near-duplicate embeddings of opposite meaning
    (e.g. "always enable X" vs "never enable X") must NOT be merged.
    """
    a = _normalize_ascii(text_a)
    b = _normalize_ascii(text_b)
    tokens_a = set(_TOKEN_RE.findall(a))
    tokens_b = set(_TOKEN_RE.findall(b))

    # 1. Negation parity (total occurrences, double-negations cancel).
    def _neg_count(text: str) -> int:
        n = 0
        for t in _TOKEN_RE.findall(text):
            if t in _POLARITY_NEGATIONS:
                n += 1
        for phrase in _POLARITY_NEGATION_PHRASES:
            n += text.count(phrase)
        return n

    if _neg_count(a) % 2 != _neg_count(b) % 2:
        return True

    # 2. Antonym pairs (single tokens).
    for token_a, token_b in _POLARITY_ANTONYM_TOKENS:
        if (token_a in tokens_a and token_b in tokens_b) or (token_a in tokens_b and token_b in tokens_a):
            return True

    # 3. Antonym pairs (multi-word phrases).
    for phrase_a, phrase_b in _POLARITY_ANTONYM_PHRASES:
        if (phrase_a in a and phrase_b in b) or (phrase_a in b and phrase_b in a):
            return True

    return False
