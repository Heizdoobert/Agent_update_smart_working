"""The autouse conftest fixture keeps the default store out of the real home."""

from __future__ import annotations

import os
from pathlib import Path

from agent_system.storage.sqlite_store import SQLiteStore


def test_default_store_is_isolated_from_real_home() -> None:
    store = SQLiteStore()
    assert store.db_path.parent == Path(os.environ["AGENT_SYSTEM_DB_DIR"])
    assert Path.home() == Path(os.environ["HOME"])
    if hasattr(os, "getuid"):
        import pwd

        real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        assert store.db_path != real_home / ".agent_system" / "agent_system.db"
