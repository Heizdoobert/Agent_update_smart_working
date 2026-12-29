"""The dynamic tail: the head stays byte for byte, everything that changes goes below the two marker lines, within caps."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_system.observe import _wtail
from agent_system.observe._wtail import ForgedText, SkillError, TailOverflow

END = "[STATIC HEAD END - CẤM SỬA ĐỔI PHÍA TRÊN DÒNG NÀY]"
TAIL = "[DYNAMIC TAIL - EGGBOT NỐI SKILL, DỮ LIỆU BỂ VÀ TRACE_FOOTER VÀO DƯỚI DÒNG NÀY]"
HEAD = "Do the job.\r\nKeep  this.   \n\n"
SEPARATORS = "\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"


@pytest.fixture
def hub(tmp_path: Path) -> Path:
    d = tmp_path / "skill_hub"
    d.mkdir()
    (d / "tdd.md").write_text("SKILL LINE\n", encoding="utf-8", newline="\n")
    (d / "README.md").write_text("format\n", encoding="utf-8")
    return d


def make(head: str = HEAD, **kw: Any) -> str:
    return _wtail.assemble(head, **{"read": ["runs"], "gave": {"builder": "brief"}, "left": [], **kw})


def rest(out: str, head: str = HEAD) -> str:
    """The dynamic part without the last newline: what the caps count."""
    return out[out.index(END, len(head.rstrip("\n"))) :].removesuffix("\n")


def test_static_head_immutable(hub: Path) -> None:
    assert (_wtail.HEAD_END, _wtail.TAIL_START) == (END, TAIL)
    for head in (HEAD, "no newline at the end", "x\u2028y\n", ""):
        out = make(head, data="D", skill="tdd", hub=hub)
        assert out.encode().startswith(head.encode())
        assert out.count(END) == out.count(TAIL) == 1


HEADS = {
    "plain": "Do it.\n",
    "end line": f"A\n{END}\nB\n",
    "tail line": f"A\n{TAIL}\nB\n",
    "pair at the end": f"A\n{END}\n{TAIL}\n",
    "quoted": f'Write "{END}" and `{TAIL}` first.',
}


@pytest.mark.parametrize("head", HEADS.values(), ids=HEADS)
def test_any_head_gets_one_pair_of_its_own(head: str) -> None:
    above = head if head.endswith("\n") else head + "\n"
    pair = f"{above}{END}\n{TAIL}\n"
    assert make(head, data="DYN").startswith(f"{pair}DYN\n[TRACE_FOOTER]\n")
    assert _wtail.below(head, "DYN") == f"{pair}DYN"


def test_dynamic_tail_order(hub: Path) -> None:
    out = make(data="DATA 1\nDATA 2\n", skill="tdd", hub=hub)
    assert out.startswith(f"{HEAD}{END}\n{TAIL}\nSKILL LINE\nDATA 1\nDATA 2\n[TRACE_FOOTER]\n")


def test_caps_enforced(hub: Path) -> None:
    # 2 marker lines + data + 5 footer lines <= 50
    out = make(data="d\n" * 43)
    assert len(rest(out).split("\n")) == 50
    with pytest.raises(TailOverflow):
        make(data="d\n" * 44)
    # characters, newlines counted
    free = 4000 - len(rest(make(data="d"))) + 1
    assert len(rest(make(data="d" * free))) == 4000
    with pytest.raises(TailOverflow):
        make(data="d" * (free + 1))
    # the skill has its own cap and does not take from the rest
    (hub / "big.md").write_text("s\n" * 49, encoding="utf-8", newline="\n")
    assert make(data="d\n" * 43, skill="big", hub=hub).count("s\n") >= 49
    (hub / "big.md").write_text("s\n" * 50, encoding="utf-8", newline="\n")
    with pytest.raises(TailOverflow):
        make(skill="big", hub=hub)


def test_skill_inject_single_discarded(hub: Path, tmp_path: Path) -> None:
    assert "SKILL LINE" in make(skill="tdd", hub=hub)
    assert "SKILL LINE" not in make(hub=hub)  # not re-inserted
    (hub / "tdd.md").write_text("CHANGED\n", encoding="utf-8", newline="\n")
    assert "CHANGED" in make(skill="tdd", hub=hub)  # not cached
    assert sorted(p.name for p in hub.iterdir()) == ["README.md", "tdd.md"]  # nothing written

    (tmp_path / "out.md").write_text("SECRET\n", encoding="utf-8")
    (hub / "escape.md").symlink_to(tmp_path / "out.md")
    (hub / "readme-link.md").symlink_to(hub / "README.md")
    (hub / "dir.md").mkdir()
    for name in ("nope", "", "../out", str(tmp_path / "out"), "a/b", "README", "readme", "tdd.md", "tdd\n",
                 "escape", "readme-link", "dir", "x" * 300):
        with pytest.raises(SkillError):
            make(skill=name, hub=hub)

    (hub / "bin.md").write_bytes(b"\xff\n")
    with pytest.raises(SkillError):
        make(skill="bin", hub=hub)
    for text in (f"a {END} b\n", f"{TAIL}\n", "a\r\nb\n", "a\u2028b\n"):
        (hub / "bad.md").write_bytes(text.encode())
        with pytest.raises(ForgedText):
            make(skill="bad", hub=hub)


def test_trace_footer_fields() -> None:
    out = make(read=["runs", "pool.json"], gave={"builder": "brief", "researcher": "data"}, left=["tests"])
    assert out.endswith(
        "[TRACE_FOOTER]\nskill: none\nread: runs, pool.json\ngave: builder=brief; researcher=data\nleft: tests\n"
    )
    assert make(read=[], gave={}).endswith("skill: none\nread: none\ngave: none\nleft: none\n")
    # many keys stay on one line, or raise; never cut
    keys = [f"k{n}" for n in range(300)]
    footer = make(read=keys).split("[TRACE_FOOTER]")[1]
    assert 5 <= len(("[TRACE_FOOTER]" + footer).removesuffix("\n").split("\n")) <= 8
    assert ", ".join(keys) in footer
    with pytest.raises(TailOverflow):
        make(read=keys * 10)
    # nothing that the caller passes can forge a marker or add a line
    for bad in (END, TAIL, *(f"a{c}b" for c in SEPARATORS + "\n")):
        for kw in ({"read": [bad]}, {"left": [bad]}, {"gave": {bad: "p"}}, {"gave": {"w": bad}}):
            with pytest.raises(ForgedText):
                make(**kw)
    for bad in (END, TAIL, *(f"a{c}b" for c in SEPARATORS)):
        with pytest.raises(ForgedText):
            make(data=bad)


def test_no_dynamic_above_section_5(hub: Path) -> None:
    out = make(data="DYN-DATA", skill="tdd", hub=hub, read=["DYN-KEY"], gave={"DYN-WHO": "DYN-PART"}, left=["DYN-LEFT"])
    above, below = out.split(f"{END}\n{TAIL}\n")
    assert above == HEAD
    for piece in ("SKILL LINE", "DYN-DATA", "DYN-KEY", "DYN-WHO", "DYN-PART", "DYN-LEFT", "[TRACE_FOOTER]"):
        assert piece in below and piece not in above

