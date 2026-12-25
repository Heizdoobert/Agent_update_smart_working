"""The dynamic tail of a brief: the static head stays byte for byte, and all that changes per call goes below two marker lines.

Order below them: the injected skill, the data, the trace footer. Too much raises `TailOverflow`: nothing is ever cut.
Nothing is cached or stored here, so a skill is in a brief only when that call names it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

HEAD_END = "[STATIC HEAD END - CẤM SỬA ĐỔI PHÍA TRÊN DÒNG NÀY]"
TAIL_START = "[DYNAMIC TAIL - EGGBOT NỐI SKILL, DỮ LIỆU BỂ VÀ TRACE_FOOTER VÀO DƯỚI DÒNG NÀY]"
HUB = Path(__file__).resolve().parents[2] / "skill_hub"
SKILL_LINES = 49
SKILL_CHARS = 4000
TAIL_LINES = 50  # the marker lines, the data and the footer; the skill has its own cap
TAIL_CHARS = 4000  # the same lines, in characters, newlines between them counted
_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
_BREAKS = "\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"  # what str.splitlines also splits on, and "\n" does not


class TailError(ValueError):
    """A brief that cannot be put together."""


class ForgedText(TailError):
    """A marker or a line break of another kind in what goes below the head."""


class SkillError(TailError):
    """No such skill, or a name or file that leaves the hub."""


class TailOverflow(TailError):
    """Over a cap."""


def _lines(text: str) -> list[str]:
    if HEAD_END in text or TAIL_START in text:
        raise ForgedText("a marker below the head")
    if any(c in text for c in _BREAKS):
        raise ForgedText("a line break other than \\n below the head")
    return text.removesuffix("\n").split("\n") if text else []


def _item(text: str) -> str:
    if "\n" in text:
        raise ForgedText("a line break in a footer field")
    _lines(text)
    return text


def skills(hub: Path) -> list[str]:
    """The names that `assemble` takes."""
    return sorted(p.stem for p in hub.glob("*.md") if _NAME.fullmatch(p.stem) and p.stem != "readme")


def labels(hub: Path) -> list[str]:
    """Line 1 of every skill, its routing metadata; only the name of one that cannot be read or has another first line."""
    out = []
    for name in skills(hub):
        try:
            with (hub / f"{name}.md").open(encoding="utf-8") as f:
                line = f.readline(200).removeprefix("# ").strip()
        except (OSError, UnicodeDecodeError):
            line = ""
        out.append(line if line.startswith(f"{name} |") else name)
    return out


def _skill(name: str, hub: Path) -> list[str]:
    if not _NAME.fullmatch(name) or name == "readme":
        raise SkillError(f"not a skill name: {name!r}")
    try:
        root = hub.resolve()
        path = (root / f"{name}.md").resolve()
        if not path.is_relative_to(root) or path.name.lower() == "readme.md" or not path.is_file():
            raise SkillError(f"no skill {name!r} in the hub")
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise SkillError(f"cannot read skill {name!r}: {type(e).__name__}") from e
    lines = _lines(text)
    chars = len("\n".join(lines))
    if len(lines) > SKILL_LINES or chars > SKILL_CHARS:
        raise TailOverflow(f"skill {name!r}: {len(lines)} lines and {chars} characters, at most {SKILL_LINES} and {SKILL_CHARS}")
    return lines


def unmarked(text: str) -> str:
    """`text` for below a marker pair: it cannot hold one of its own."""
    return text.replace(HEAD_END, "(marker)").replace(TAIL_START, "(marker)")


def below(head: str, text: str) -> str:
    """`head` unchanged, whatever is in it, the marker pair, and `text` under it, without the caps of a tail."""
    above = head if not head or head.endswith("\n") else head + "\n"
    return f"{above}{HEAD_END}\n{TAIL_START}\n{unmarked(text)}"


def assemble(
    head: str,
    *,
    read: Sequence[str],
    gave: Mapping[str, str],
    left: Sequence[str],
    data: str = "",
    skill: str | None = None,
    hub: Path = HUB,
) -> str:
    """`head` unchanged, whatever is in it, then the marker pair and the tail.

    `read`: keys or tables read; `gave`: who got which part; `left`: not yet processed.
    """
    marks = [HEAD_END, TAIL_START]
    injected = [] if skill is None else _skill(skill, hub)
    payload = _lines(data)
    footer = [
        "[TRACE_FOOTER]",
        f"skill: {skill or 'none'}",
        f"read: {', '.join(map(_item, read)) or 'none'}",
        f"gave: {'; '.join(f'{_item(who)}={_item(part)}' for who, part in gave.items()) or 'none'}",
        f"left: {', '.join(map(_item, left)) or 'none'}",
    ]
    counted = [*marks, *payload, *footer]
    chars = len("\n".join(counted))
    if len(counted) > TAIL_LINES or chars > TAIL_CHARS:
        raise TailOverflow(f"tail: {len(counted)} lines and {chars} characters, at most {TAIL_LINES} and {TAIL_CHARS}")
    above = head if not head or head.endswith("\n") else head + "\n"
    below = [*injected, *payload, *footer]
    return above + "".join(f"{line}\n" for line in marks + below)
