"""Atomic user-config writes (r6): a failed write leaves the original byte-identical and no temp file behind."""

from __future__ import annotations

import errno
import json
import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import IO

import pytest

from agent_system.sdk import installer

FAKE_CMD = "/abs/agent-system"
ORIGINAL_JSON = b'{"mcpServers": {"other": {"command": "x", "args": []}}, "theme": "dark"}\n'
ORIGINAL_YAML = b"model: local\n# keep me\nmcp_servers:\n  other:\n    command: y\n    args: []\n"
ORIGINAL_RULES = b"# my own rules\n" + b"line\n" * 50

WRITERS: dict[str, tuple[bytes, Callable[[Path], object]]] = {
    "mcp-json": (ORIGINAL_JSON, lambda p: installer.inject_mcp_config(p)),
    "opencode-json": (ORIGINAL_JSON, lambda p: installer.inject_opencode_mcp_json(p, FAKE_CMD, ["mcp"])),
    "hermes-yaml": (ORIGINAL_YAML, lambda p: installer.write_hermes_mcp_yaml(p, FAKE_CMD, ["mcp"])),
    "rules-block": (ORIGINAL_RULES, lambda p: installer.write_managed_block(p, "BODY")),
}


@pytest.fixture(autouse=True)
def fixed_cmd(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(installer, "resolve_command", lambda: FAKE_CMD)


def _enospc_after_half(fh: IO[str], text: str) -> None:
    fh.write(text[: len(text) // 2])
    fh.flush()
    raise OSError(errno.ENOSPC, "No space left on device")


@pytest.mark.parametrize("name", list(WRITERS))
def test_mid_write_failure_leaves_original_byte_identical_and_no_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    original, write = WRITERS[name]
    cfg = tmp_path / "config"
    cfg.write_bytes(original)
    monkeypatch.setattr(installer, "_write_temp", _enospc_after_half)

    with pytest.raises(OSError) as info:
        write(cfg)

    assert info.value.errno == errno.ENOSPC
    assert cfg.read_bytes() == original
    assert sorted(os.listdir(tmp_path)) == ["config"]


@pytest.mark.parametrize("name", list(WRITERS))
def test_fsync_failure_leaves_original_byte_identical(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    original, write = WRITERS[name]
    cfg = tmp_path / "config"
    cfg.write_bytes(original)

    def eio(fd: int) -> None:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(installer.os, "fsync", eio)
    with pytest.raises(OSError):
        write(cfg)

    assert cfg.read_bytes() == original
    assert sorted(os.listdir(tmp_path)) == ["config"]


def test_replace_failure_removes_temp_and_keeps_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "mcp.json"
    cfg.write_bytes(ORIGINAL_JSON)

    def eio(src: str, dst: str) -> None:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(installer.os, "replace", eio)
    with pytest.raises(OSError):
        installer.inject_mcp_config(cfg)

    assert cfg.read_bytes() == ORIGINAL_JSON
    assert sorted(os.listdir(tmp_path)) == ["mcp.json"]


@pytest.mark.parametrize("name", list(WRITERS))
def test_success_leaves_only_the_config_file(tmp_path: Path, name: str) -> None:
    _, write = WRITERS[name]
    cfg = tmp_path / "config"
    cfg.write_bytes(WRITERS[name][0])
    write(cfg)
    assert sorted(os.listdir(tmp_path)) == ["config"]
    assert cfg.read_bytes() != WRITERS[name][0]


@pytest.mark.skipif(os.name != "posix", reason="permission bits are POSIX-only")
@pytest.mark.parametrize("name", list(WRITERS))
def test_permission_bits_preserved_on_replace(tmp_path: Path, name: str) -> None:
    _, write = WRITERS[name]
    cfg = tmp_path / "config"
    cfg.write_bytes(WRITERS[name][0])
    os.chmod(cfg, 0o640)
    write(cfg)
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o640


@pytest.mark.skipif(os.name != "posix", reason="umask is POSIX-only")
def test_new_file_gets_umask_default_mode(tmp_path: Path) -> None:
    mask = os.umask(0)
    os.umask(mask)
    cfg = tmp_path / "new" / "mcp.json"
    installer.inject_mcp_config(cfg)
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o666 & ~mask
    assert json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]["agent-system"]["command"] == FAKE_CMD


@pytest.mark.skipif(os.name != "posix", reason="symlinks and modes are POSIX-only")
def test_symlinked_config_keeps_link_and_replaces_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_dir = tmp_path / "dotfiles"
    real_dir.mkdir()
    real = real_dir / "mcp.json"
    real.write_bytes(ORIGINAL_JSON)
    os.chmod(real, 0o600)
    link = tmp_path / "link.json"
    link.symlink_to(real)

    installer.inject_mcp_config(link)

    assert link.is_symlink() and os.readlink(link) == str(real)
    assert json.loads(real.read_text(encoding="utf-8"))["mcpServers"]["agent-system"]["command"] == FAKE_CMD
    assert stat.S_IMODE(real.stat().st_mode) == 0o600
    assert sorted(os.listdir(real_dir)) == ["mcp.json"]

    monkeypatch.setattr(installer, "_write_temp", _enospc_after_half)
    before = real.read_bytes()
    with pytest.raises(OSError):
        installer.inject_mcp_config(link)
    assert link.is_symlink() and real.read_bytes() == before
    assert sorted(os.listdir(real_dir)) == ["mcp.json"]


def test_temp_cleanup_failure_does_not_mask_original_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "mcp.json"
    cfg.write_bytes(ORIGINAL_JSON)
    monkeypatch.setattr(installer, "_write_temp", _enospc_after_half)

    def denied(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(Path, "unlink", denied)
    with pytest.raises(OSError) as info:
        installer.inject_mcp_config(cfg)

    assert info.value.errno == errno.ENOSPC
    assert cfg.read_bytes() == ORIGINAL_JSON


@pytest.mark.parametrize(
    "write",
    [
        lambda p: installer.inject_mcp_config(p),
        lambda p: installer.inject_opencode_mcp_json(p, FAKE_CMD, ["mcp"]),
    ],
)
def test_existing_non_ascii_user_data_is_written_unescaped(tmp_path: Path, write: Callable[[Path], object]) -> None:
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"theme": "Đậm"}, ensure_ascii=False), encoding="utf-8")
    write(cfg)
    assert "Đậm".encode() in cfg.read_bytes()
    assert b"\\u0110" not in cfg.read_bytes()
