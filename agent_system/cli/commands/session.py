"""Session token accounting command."""

from __future__ import annotations

import argparse
import json
import sys

from agent_system.core.session import SessionManager


def cmd_session(args: argparse.Namespace) -> int:
    # Quản lý session: list / get / set / delete — lưu trạng thái giữa các lần chạy CLI
    """Session state inspection and manipulation."""
    mgr = SessionManager()

    if args.session_action == "list":
        sessions = mgr.list_sessions()
        sys.stdout.write(json.dumps(sessions, indent=2) + "\n")
        return 0

    elif args.session_action == "get":
        sess = mgr.get_session(args.id)
        if not sess:
            sys.stderr.write(f"Session '{args.id}' not found.\n")
            return 1
        sys.stdout.write(json.dumps(sess.data, indent=2, ensure_ascii=False) + "\n")
        return 0

    elif args.session_action == "set":
        sess = mgr.get_or_create(args.id)
        sess.set(args.key, args.value)
        mgr.save_session(sess)
        sys.stdout.write(f"Updated session '{args.id}': {args.key} = {args.value}\n")
        return 0

    elif args.session_action == "delete":
        deleted = mgr.delete_session(args.id)
        sys.stdout.write(f"Deleted session '{args.id}': {deleted}\n")
        return 0

    sys.stderr.write("Unknown session action.\n")
    return 1
