"""Flag ledger check (runtime-truth Slice 1).

Literal-string scan (regex over source text, not AST): every ``AGENT_SYSTEM_[A-Z_]+``
token in ``agent_system/**/*.py`` must be a config key (exempt by name below) or have
a row in ``docs/reference/flags.md`` with owner, default and an ISO expiry that has
not passed.
"""

from __future__ import annotations

import re
import shutil
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
LEDGER = REPO / "docs" / "reference" / "flags.md"
SOURCE = REPO / "agent_system"

TOKEN_RE = re.compile(r"AGENT_SYSTEM_[A-Z_]+")
ROW_RE = re.compile(r"^\|\s*`(AGENT_SYSTEM_[A-Z_]+)`\s*\|(.*)$")
CONFIG_EXEMPT = frozenset({"AGENT_SYSTEM_NO_EMBED", "AGENT_SYSTEM_DB_DIR", "AGENT_SYSTEM_CLAUDE", "AGENT_SYSTEM_NO_WIZARD"})


def _parse_ledger(ledger: Path) -> dict[str, list[str]]:
    rows: dict[str, list[str]] = {}
    for line in ledger.read_text(encoding="utf-8").splitlines():
        match = ROW_RE.match(line)
        if match:
            rows[match.group(1)] = [cell.strip() for cell in match.group(2).split("|")]
    return rows


def _source_tokens(source_root: Path) -> set[str]:
    tokens: set[str] = set()
    for path in source_root.rglob("*.py"):
        tokens.update(TOKEN_RE.findall(path.read_text(encoding="utf-8")))
    return tokens


def check_ledger(ledger_path: Path, source_root: Path, today: date | None = None) -> list[str]:
    """Return a list of problems; an empty list means the ledger passes."""
    today = today or date.today()
    problems: list[str] = []
    rows = _parse_ledger(ledger_path)
    for token in sorted(_source_tokens(source_root) - CONFIG_EXEMPT):
        if token not in rows:
            problems.append(f"{token}: used in source but has no ledger row")
    for flag, cells in sorted(rows.items()):
        # cells: default, owner, expiry, removal action, trailing empty
        default, owner, expiry = (cells + ["", "", ""])[0:3]
        if not default:
            problems.append(f"{flag}: missing default")
        if not owner:
            problems.append(f"{flag}: missing owner")
        try:
            expires = date.fromisoformat(expiry)
        except ValueError:
            problems.append(f"{flag}: expiry is not an ISO date: {expiry!r}")
            continue
        if today > expires:
            problems.append(f"{flag}: expired on {expires.isoformat()}")
    return problems


def test_real_ledger_passes() -> None:
    assert check_ledger(LEDGER, SOURCE) == []


def test_real_ledger_has_slice1_flags() -> None:
    rows = _parse_ledger(LEDGER)
    assert {"AGENT_SYSTEM_EVENTS", "AGENT_SYSTEM_LLM_PATCH"} <= set(rows)
    for flag in ("AGENT_SYSTEM_EVENTS", "AGENT_SYSTEM_LLM_PATCH"):
        default, owner, expiry = rows[flag][0:3]
        assert default.startswith("off")
        assert owner == "repo maintainer"
        assert expiry == "2027-06-30"


def test_config_keys_are_exempt_and_need_no_row() -> None:
    assert CONFIG_EXEMPT <= _source_tokens(SOURCE)  # exempt list matches real config keys
    assert not any(p.split(":")[0] in CONFIG_EXEMPT for p in check_ledger(LEDGER, SOURCE))


def test_removed_row_fails(tmp_path: Path) -> None:
    ledger = tmp_path / "flags.md"
    lines = [line for line in LEDGER.read_text(encoding="utf-8").splitlines(keepends=True) if not line.startswith("| `AGENT_SYSTEM_EVENTS`")]
    ledger.write_text("".join(lines), encoding="utf-8")
    problems = check_ledger(ledger, SOURCE)
    assert any(p.startswith("AGENT_SYSTEM_EVENTS: used in source") for p in problems)


def test_expired_row_fails() -> None:
    problems = check_ledger(LEDGER, SOURCE, today=date(2027, 7, 1))
    assert "AGENT_SYSTEM_EVENTS: expired on 2027-06-30" in problems
    assert "AGENT_SYSTEM_LLM_PATCH: expired on 2027-06-30" in problems


def test_expiry_day_itself_passes() -> None:
    assert check_ledger(LEDGER, SOURCE, today=date(2027, 6, 30)) == []


def test_missing_owner_and_bad_expiry_fail(tmp_path: Path) -> None:
    ledger = tmp_path / "flags.md"
    text = LEDGER.read_text(encoding="utf-8")
    text = text.replace("| repo maintainer | 2027-06-30 | Unset", "|  | 2027-06-30 | Unset", 1)
    text = text.replace("| repo maintainer | 2027-06-30 | Existing", "| repo maintainer | next year | Existing", 1)
    ledger.write_text(text, encoding="utf-8")
    problems = check_ledger(ledger, SOURCE)
    assert "AGENT_SYSTEM_EVENTS: missing owner" in problems
    assert any(p.startswith("AGENT_SYSTEM_LLM_PATCH: expiry is not an ISO date") for p in problems)


def test_unledgered_flag_in_new_source_fails(tmp_path: Path) -> None:
    src = tmp_path / "pkg"
    src.mkdir()
    shutil.copy(REPO / "agent_system" / "__init__.py", src / "__init__.py")
    (src / "new_gate.py").write_text('import os\nON = os.environ.get("AGENT_SYSTEM_BRAND_NEW") == "1"\n', encoding="utf-8")
    problems = check_ledger(LEDGER, src)
    assert problems == ["AGENT_SYSTEM_BRAND_NEW: used in source but has no ledger row"]
