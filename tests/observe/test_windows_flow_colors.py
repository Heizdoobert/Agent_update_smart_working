"""Flow rows: the tokens of each agent, and a title in the colour of the role."""

from typing import Any

from agent_system.observe import _winboard, _wintop, _wrole


def _draw(job: Any, width: int = 120) -> list[tuple[str, str]]:
    got: list[tuple[str, str]] = []

    class Canvas:
        round = False

        def put(self, y: int, x: int, line: Any, end: int, bg: str = "") -> int:
            got.extend(line)
            return x

        def raw(self, *a: Any) -> None:
            pass

    row = _winboard.Row(job.id, job, title=job.description)
    _winboard._job_lines(Canvas(), 0, 0, width, 2, row, False, 0)  # type: ignore[arg-type]
    return got


def _job(depth: int, state: str = "running", used: int = 0) -> Any:
    job = _wintop.Job("a", state, "a", description="title", used=used)
    job.depth = depth
    return job


def test_title_has_the_colour_of_its_role() -> None:
    def title(role: str, state: str = "running") -> str:
        job = _job(0, state)
        job.role, job.group = role, _wrole.group(role) if role else ""
        return next(s for t, s in _draw(job) if t == "title")

    assert (title("builder"), title("builder", "done"), title("reviewer")) == ("buildb", "build", "qab")
    assert (title(""), title("", "done")) == ("b", "comment")


def test_tokens_shown_only_when_known() -> None:
    for width in (80, 120):
        assert any(t.strip() == "12k ctx" for t, _ in _draw(_job(0, used=12_300), width))
        assert not any("ctx" in t for t, _ in _draw(_job(0), width))
