"""Structural and UTF-8 safe payload truncator for context management."""

from __future__ import annotations

import json
import re
from bisect import bisect_right
from hashlib import sha256
from typing import Any


def _json_bytes(obj: Any) -> int:
    """Compute UTF-8 byte length of a JSON-serialized object."""
    return len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


class ContextBudget:
    """Context budgets for a local 256k-window model (bytes, unless suffixed _CHARS).

    Values keep the injected memory block in the ~16k-32k token range so that
    prefill (TTFT) on local hardware stays fast while still giving the model
    room for parent-child expanded context.
    """

    INSIGHT_MAX_CHARS = 200            # characters (NOT bytes): short insight clamp for rank 4+ prompt blocks
    SCRATCHPAD_STEP_BYTES = 16_384     # ~4k tokens per scratchpad observation
    EPISODIC_PARENT_BYTES = 32_768     # ~8k tokens to expand one parent trace/recipe
    TOTAL_MEMORY_PROMPT_BYTES = 98_304  # ~24k tokens total memory injection ceiling
    MCP_DEFAULT_BYTES = 16_384         # MCP gateway default egress: ~4k tokens per tool result
    MCP_EXPANDED_BYTES = 49_152        # MCP gateway expanded egress: ~12k tokens (expand_parents / agent_context_prepare)
    RETRIEVAL_ITEM_BYTES = 3072        # one retrieved memory or skill, as JSON
    RETRIEVAL_PAYLOAD_BYTES = 9216     # one whole retrieval payload, as JSON


class StructuralTruncator:
    """Safe truncator ensuring UTF-8 integrity and JSON validity within byte limits."""

    DEFAULT_MAX_BYTES = 3072  # 3KB context limit fallback

    @classmethod
    def truncate_text(
        cls,
        text: str,
        max_bytes: int = DEFAULT_MAX_BYTES,
        suffix: str = "\n... [TRUNCATED]",
    ) -> str:
        """Truncate text safely preserving multi-byte UTF-8 character boundaries.

        Prefers breaking at line boundaries when feasible. When the cut lands
        inside an open code fence, the ``... [TRUNCATED]`` marker is inserted
        BEFORE the closing fence so the LLM sees the tail was elided and the
        fence still closes cleanly.
        """
        encoded = text.encode("utf-8")
        if len(encoded) <= max_bytes:
            return text

        suffix_bytes = suffix.encode("utf-8")
        if len(suffix_bytes) >= max_bytes:
            truncated = suffix_bytes[:max_bytes].decode("utf-8", errors="ignore")
            while len(truncated.encode("utf-8")) > max_bytes and truncated:
                truncated = truncated[:-1]
            return truncated

        target_bytes = max_bytes - len(suffix_bytes)
        truncated_raw = encoded[:target_bytes].decode("utf-8", errors="ignore")

        # Try clean newline break if reasonably close to the end
        last_newline = truncated_raw.rfind("\n")
        if last_newline != -1 and last_newline >= len(truncated_raw) * 0.7:
            truncated_raw = truncated_raw[:last_newline]

        # Truncation marker inserted BEFORE the closing fence when the cut
        # lands inside an open code fence, so the LLM recognizes the tail was
        # elided while the fence still closes cleanly.
        marker = "\n... [TRUNCATED]\n"
        close_fence = "```"
        marker_bytes = (marker + close_fence).encode("utf-8")
        # Preserve markdown code block syntax
        if truncated_raw.count("```") % 2 == 1:
            adjusted_target = max_bytes - len(marker_bytes) - len(suffix_bytes)
            if adjusted_target > 0:
                truncated_raw = encoded[:adjusted_target].decode("utf-8", errors="ignore")
                last_nl = truncated_raw.rfind("\n")
                if last_nl != -1 and last_nl >= len(truncated_raw) * 0.7:
                    truncated_raw = truncated_raw[:last_nl]
                truncated_raw += marker + close_fence
            else:
                truncated_raw = ""

        result = truncated_raw + suffix
        # Ensure strict compliance (degraded path: re-close the fence; the
        # suffix itself still carries the "... [TRUNCATED]" marker)
        while len(result.encode("utf-8")) > max_bytes and len(truncated_raw) > 0:
            truncated_raw = truncated_raw[:-1]
            if truncated_raw.count("```") % 2 == 1:
                candidate = truncated_raw + close_fence + suffix
                if len(candidate.encode("utf-8")) <= max_bytes:
                    result = candidate
                    break
            result = truncated_raw + suffix
        return result

    @classmethod
    def truncate_json(
        cls,
        data: dict[str, Any] | list[Any] | Any,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> dict[str, Any] | list[Any] | Any:
        """Truncate JSON data structurally so the output remains valid, parseable JSON within max_bytes."""
        if _json_bytes(data) <= max_bytes:
            return data

        if isinstance(data, list):
            trimmed_list: list[Any] = []
            for item in data:
                candidate = trimmed_list + [item, {"_truncated": f"{len(data) - len(trimmed_list)} omitted"}]
                if _json_bytes(candidate) > max_bytes:
                    break
                trimmed_list.append(item)
            if len(trimmed_list) < len(data):
                indicator = {"_truncated": f"{len(data) - len(trimmed_list)} omitted"}
                while trimmed_list and _json_bytes(trimmed_list + [indicator]) > max_bytes:
                    trimmed_list.pop()
                if _json_bytes(trimmed_list + [indicator]) <= max_bytes:
                    trimmed_list.append(indicator)
            if _json_bytes(trimmed_list) > max_bytes:
                # "[]" is 2 bytes; below 2 no JSON container fits. "" matches truncate_payload's tiny-budget output.
                return [] if max_bytes >= 2 else ""
            return trimmed_list

        if isinstance(data, dict):
            trimmed_dict: dict[str, Any] = {}
            # Smallest values first, so one oversize value cannot push out the small keys after it.
            keys = sorted(data, key=lambda k: _json_bytes(data[k]))
            for k in keys:
                v = data[k]
                candidate_dict = dict(trimmed_dict)
                candidate_dict[k] = v
                if _json_bytes(candidate_dict) > max_bytes:
                    if isinstance(v, (dict, list)):
                        budget = max_bytes - _json_bytes(trimmed_dict) - 32
                        if budget > 64:
                            sub = cls.truncate_json(v, max_bytes=budget)
                            candidate_dict[k] = sub
                            if _json_bytes(candidate_dict) <= max_bytes:
                                trimmed_dict[k] = sub
                                continue
                    continue
                trimmed_dict[k] = v

            omitted = len(keys) - len(trimmed_dict)
            if omitted > 0:
                trimmed_dict["_omitted"] = f"{omitted} keys"
                # If adding indicator exceeds budget, pop items until it fits
                while _json_bytes(trimmed_dict) > max_bytes and len(trimmed_dict) > 1:
                    keys_to_remove = [k for k in trimmed_dict if k != "_omitted"]
                    if not keys_to_remove:
                        break
                    del trimmed_dict[keys_to_remove[-1]]
                    omitted += 1
                    trimmed_dict["_omitted"] = f"{omitted} keys"

            # Final safety check: if still exceeding, degrade to minimal dict
            if _json_bytes(trimmed_dict) > max_bytes:
                for cand in [{"_truncated": True}, {}]:
                    if _json_bytes(cand) <= max_bytes:
                        return cand
                # Reached only when max_bytes < 2 ("{}" is 2 bytes). Same "" sentinel as the list branch.
                return ""

            return {k: trimmed_dict[k] for k in [*data, "_omitted"] if k in trimmed_dict}

        # Fallback for scalar types
        return cls.truncate_text(str(data), max_bytes=max_bytes)

    @classmethod
    def truncate_chars(cls, text: str, max_chars: int = 200, suffix: str = "\n... [TRUNCATED]") -> str:
        """Truncate by CHARACTER count (not bytes).

        Distinct from :meth:`truncate_text`, which is byte-budgeted (UTF-8 safe)
        and preserves code-fence structure. This variant honours a character
        budget, matching the semantics of ``ContextBudget.INSIGHT_MAX_CHARS``
        (named and documented in *characters*). The default suffix mirrors
        :meth:`truncate_text`'s marker so stored insight content stays within the
        same caller-side length bound.
        """
        if max_chars <= 0:
            return ""
        if len(text) <= max_chars:
            return text
        if len(suffix) >= max_chars:
            return suffix[:max_chars]
        return text[: max_chars - len(suffix)] + suffix

    @classmethod
    def truncate_payload(cls, raw: Any, max_bytes: int = DEFAULT_MAX_BYTES) -> str:
        """Autodetect JSON vs plain text and safely truncate within byte limit.

        Always returns a string. When ``raw`` is a dict/list it is JSON-serialized
        (valid JSON is preserved on the way down, not raw-cut).

        Budget contract for JSON payloads: below 2 bytes no valid JSON document
        fits in general, so the result is ``""`` (scalar numbers may still fall
        back to a one-byte literal). The default budget is ``DEFAULT_MAX_BYTES``
        (3072 bytes).
        """
        if not isinstance(raw, str):
            try:
                raw = json.dumps(raw, ensure_ascii=False)
            except (TypeError, ValueError):
                raw = str(raw)
        text = str(raw)
        if len(text.encode("utf-8")) <= max_bytes:
            return text

        try:
            parsed = json.loads(text)
            is_json = True
        except (json.JSONDecodeError, TypeError):
            is_json = False
            parsed = None

        if is_json:
            truncated_obj = cls.truncate_json(parsed, max_bytes=max_bytes)
            res = json.dumps(truncated_obj, ensure_ascii=False)
            if len(res.encode("utf-8")) <= max_bytes:
                return res

            # Ensure valid minimal JSON fallback under tight byte budgets
            if isinstance(parsed, dict):
                fallbacks = ['{"_truncated":true}', '{}']
            elif isinstance(parsed, list):
                fallbacks = ['[{"_truncated":true}]', '[]']
            elif isinstance(parsed, str):
                fallbacks = ['""']
            else:
                fallbacks = ['null', '0', '{}']

            for cand in fallbacks:
                if len(cand.encode("utf-8")) <= max_bytes:
                    return cand

            if max_bytes >= 2:
                return "{}" if isinstance(parsed, dict) else "[]"
            return ""

        return cls.truncate_text(text, max_bytes=max_bytes)


def _cut_json(text: str, budget: int, suffix: str = "\n... [TRUNCATED]") -> str:
    """Cut ``text`` until its JSON form, quotes included, fits in ``budget`` bytes."""
    if _json_bytes(text) <= budget:
        return text

    def size_at(limit: int) -> int:
        return _json_bytes(StructuralTruncator.truncate_text(text, max_bytes=limit, suffix=suffix))

    # Bisect for the longest cut that fits: JSON escapes inflate parts of a text up to six times.
    limit = bisect_right(range(budget + 1), budget, key=size_at) - 1
    if limit < 64 and "```" in text:  # a closed fence costs 36 bytes: drop marks and language, keep the text
        return _cut_json(re.sub(r"```(?:[\w+-]*\n)?", "", text), budget, "... [TRUNCATED]")  # no newline: 2 bytes
    cut = StructuralTruncator.truncate_text(text, max_bytes=max(limit, 0), suffix=suffix)
    if cut.count("```") % 2:  # truncate_text can close a fence that its shorter cut never opened
        head, _, tail = cut.rpartition("```")
        cut = head + tail
    return cut


def _shares(sizes: list[int], budget: int) -> list[int]:
    """Split ``budget``, smallest first: what fits an equal share of the rest stays whole."""
    shares = [0] * len(sizes)
    for left, i in zip(range(len(sizes), 0, -1), sorted(range(len(sizes)), key=sizes.__getitem__), strict=True):
        shares[i] = min(sizes[i], budget // left)
        budget -= shares[i]
    return shares


def _short_id(text: str, budget: int) -> str:
    """Shorten an id to ``budget`` bytes of JSON: both ends stay, a digest of the whole id keeps it unique."""
    if _json_bytes(text) <= budget:
        return text
    mark = f"~{sha256(text.encode('utf-8')).hexdigest()[:12]}~"
    keep = max(budget, 0) // 2
    while keep and _json_bytes(text[:keep] + mark + text[-keep:]) > budget:
        keep -= 1
    return text[:keep] + mark + text[len(text) - keep :]


def _fit(
    items: list[dict[str, Any]], budget: int, item_bytes: int = ContextBudget.RETRIEVAL_ITEM_BYTES
) -> list[dict[str, Any]]:
    """Fit memories and skills into ``budget`` bytes of JSON, each into ``item_bytes``, without dropping one."""
    ids = ("id", "item_id")
    texts = [[k for k, v in item.items() if isinstance(v, str) and k not in ids] for item in items]

    def floor(item: dict[str, Any], keys: list[str]) -> int:
        """Bytes of an item with whole ids and empty texts; lists and dicts can be dropped."""
        kept = {k: v for k, v in item.items() if not isinstance(v, (dict, list))}
        return _json_bytes({**kept, **dict.fromkeys(keys, "")})

    floors = [floor(i, k) for i, k in zip(items, texts, strict=True)]
    if items and (sum(floors) > budget or max(floors) > item_bytes):  # ids alone cannot fit: shorten them
        cap = min(item_bytes, budget // len(items))
        items = list(items)
        for n, (item, keys) in enumerate(zip(items, texts, strict=True)):
            if floors[n] > cap:
                for k in (k for k in ids if isinstance(item.get(k), str)):
                    spare = cap - floors[n] + _json_bytes(item[k]) - 64  # 64: room left for content
                    items[n] = {**item, k: _short_id(item[k], spare)}
                floors[n] = floor(items[n], keys)
    # Ids first, then the rest of the budget is shared out for the texts.
    extra = _shares(
        [max(min(_json_bytes(i), item_bytes) - f, 0) for i, f in zip(items, floors, strict=True)],
        max(budget - sum(floors), 0),
    )
    fitted: list[dict[str, Any]] = []
    for item, keys, base, more in zip(items, texts, floors, extra, strict=True):
        share = min(base + more, item_bytes)
        room = share - _json_bytes({**item, **dict.fromkeys(keys, "")}) + 2 * len(keys)  # 2: quotes of a text
        # Odd fields that are not text must not empty the texts: half the share. truncate_json drops those.
        cuts = _shares([_json_bytes(item[k]) for k in keys], room if room >= 0 else share // 2)
        cut = {**item, **{k: _cut_json(item[k], n) for k, n in zip(keys, cuts, strict=True)}}
        fitted.append(StructuralTruncator.truncate_json(cut, max_bytes=share))  # type: ignore[arg-type]
    return fitted


def sandwich(items: list[Any]) -> list[Any]:
    """Anti 'Lost in the Middle' order of a ranked list: best first, second-best last."""
    return [items[0], *items[2:], items[1]] if len(items) > 2 else list(items)
