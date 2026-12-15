"""Shared CLI input helper."""

from __future__ import annotations

import sys
from pathlib import Path


def _read_input(file_arg: str | None = None) -> str:
    # Đọc input từ: chuỗi JSON inline, đường dẫn file, hoặc stdin (nếu là '-' hoặc pipe)
    """Read input from inline JSON string, file path, or stdin if '-' or piped."""
    if not file_arg:
        # Không truyền tham số: nếu stdin có dữ liệu pipe vào thì đọc, ngược lại trả chuỗi rỗng
        if not sys.stdin.isatty():
            return sys.stdin.read()
        return ""

    stripped = file_arg.strip()
    # Nếu chuỗi bắt đầu bằng { hoặc [ thì coi như JSON inline, trả về nguyên văn
    if (stripped.startswith("{") and stripped.endswith("}")) or (stripped.startswith("[") and stripped.endswith("]")):
        return file_arg

    # Ngược lại coi là đường dẫn file
    if file_arg != "-":
        try:
            p = Path(file_arg)
            if p.is_file():
                return p.read_text(encoding="utf-8")
        except OSError:
            pass
        sys.stderr.write(f"Error: File '{file_arg}' not found.\n")
        sys.exit(1)

    # file_arg == '-' hoặc stdin có dữ liệu pipe: đọc từ stdin
    if not sys.stdin.isatty() or file_arg == "-":
        return sys.stdin.read()

    return ""
