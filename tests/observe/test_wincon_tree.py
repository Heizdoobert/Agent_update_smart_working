"""wincon ends a console's process tree by parent pids, and Windows uses pids again. A made-up process table, so it runs anywhere."""

from __future__ import annotations

import pytest
import wincon


def test_tree_leaves_out_an_older_process_with_a_reused_parent_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    # 724 was the pid of a parent of `old.exe` that has ended; the console's starter has it now
    table = [(800, 724, "old.exe"), (900, 800, "pytest.exe"), (724, 900, "boot.exe"), (5148, 724, "app.exe")]
    monkeypatch.setattr(wincon, "_processes", lambda: table)
    assert [p[0] for p in wincon._tree({724}, {800, 900})] == [724, 5148]
