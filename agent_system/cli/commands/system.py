"""Doctor and metrics reporting commands."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from agent_system.metrics import (
    FLOW_RETRY_CEILING,
    FLOW_RETRY_CEILING_SINGLE,
    Metric,
    compute_runtime_metrics,
    context_usage_pct,
    flow_should_handoff,
    get_default_telemetry,
    input_output_ratio,
    kv_cache_hit_rate,
    rollback_rate,
    self_verification_rate,
    token_shift_to_verification,
    tool_count,
)


def cmd_doctor(args: argparse.Namespace) -> int:
    # Báo cáo sức khỏe hệ thống: memory DB, embeddings, MCP client, flow-task bridge
    # Exit code 1 nếu có check fail (dùng được trong CI/script)
    """Print a health report; exit 1 when a required check fails."""
    from agent_system import doctor

    report = doctor.run()
    # --json in JSON thuần; mặc định in bản render dễ đọc
    sys.stdout.write(json.dumps(report, indent=2) + "\n" if args.json else doctor.render(report))
    return 0 if report["ok"] else 1


def cmd_metrics(args: argparse.Namespace) -> int:
    """Render the KPI dashboard (M3/M6). Computes from handoff files, never a server.

    Never crashes on missing data: metrics with no source report level='no_data'.
    """
    root = Path.cwd()

    def _read(p: Path) -> str | None:
        try:
            return p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    progress = _read(root / "claude-progress.txt")
    feats_raw = _read(root / "features.json")

    # context usage % — last "NN%" mentioned in progress (or --context override)
    ctx_tokens = ctx_window = None
    m = re.search(r"(\d{1,3})\s*%", progress or "")
    if m:
        pct = min(99, int(m.group(1)))
        ctx_tokens, ctx_window = pct, 100
    if getattr(args, "context_pct", None) is not None:
        ctx_tokens, ctx_window = min(99, args.context_pct), 100

    # self-verification from features.json (done / total)
    proven = total = None
    if feats_raw:
        try:
            feats = json.loads(feats_raw).get("features", [])
            if feats:
                total = len(feats)
                proven = sum(1 for f in feats if f.get("status") == "done")
        except (json.JSONDecodeError, AttributeError):
            pass

    # Tiles fed by hard-coded None inputs always render level=no_data: kv_cache_hit_rate,
    # input_output_ratio, rollback_rate and token_shift_to_verification have no data source
    # wired into the CLI yet. They are reported as no_data rather than fabricated.
    # rollback — no revert source configured yet => no_data (documented, not fabricated)
    dash = [
        context_usage_pct(ctx_tokens, ctx_window),
        kv_cache_hit_rate(None, None),
        input_output_ratio(None, None),
        tool_count(getattr(args, "tool_surface", None)),  # CLI subcommand count set by build_parser
        rollback_rate(None, None),
        self_verification_rate(proven, total),
        token_shift_to_verification(None, None),
        Metric(
            name="flow_retry_ceiling",
            value=float(FLOW_RETRY_CEILING),
            level="safe",
            action=(
                f"parallel FLOW loop: {FLOW_RETRY_CEILING} fails -> Human Gate; single loop keeps {FLOW_RETRY_CEILING_SINGLE} (THIẾT §18.5)"
            ),
        ),
    ]

    # Runtime Telemetry (spec §1): surface the in-process collector alongside
    # the 8-metric dashboard. A CLI invocation is a different process than the
    # MCP server, so its own collector is typically empty -> 9 no_data rows.
    # That is honest (documented, not fabricated) and satisfies the spec's
    # "cmd_metrics có thể hiển thị thêm phần Runtime Telemetry".
    runtime = compute_runtime_metrics()

    # v0.5 --by-tool: per-tool MCP telemetry breakdown (from the in-process
    # collector of THIS process; empty {} in a fresh CLI invocation).
    if getattr(args, "by_tool", False):
        by_tool = get_default_telemetry().snapshot().get("by_tool", {})
        if args.json:
            sys.stdout.write(json.dumps(by_tool, indent=2, ensure_ascii=False) + "\n")
            return 0
        sys.stdout.write("=== Per-Tool Telemetry (v0.5) ===\n")
        if not by_tool:
            sys.stdout.write("  (no MCP dispatches recorded in this process)\n")
        for name in sorted(by_tool):
            t = by_tool[name]
            sys.stdout.write(f"  {name:<28} calls={t['calls']}  avg_bytes={t['avg_bytes']}  utilization_avg={t['utilization_avg']}\n")
        return 0

    if args.json:
        # Flat named array (dashboard + runtime telemetry); entries are
        # disambiguated by Metric.name, so positional consumers are unaffected
        # by the added Runtime Telemetry section required by spec §1.
        sys.stdout.write(json.dumps([d.to_dict() for d in dash + runtime], indent=2, ensure_ascii=False) + "\n")
        return 0

    def _print_metric(d: Metric) -> None:
        dd = d.to_dict()
        val = dd.get("value")
        val_s = "n/a" if val != val else (str(val))  # NaN -> n/a
        sys.stdout.write(f"  [{dd['level']:<8}] {dd['name']:<28} = {val_s}\n")
        sys.stdout.write(f"               action: {dd['action']}\n")

    # text table
    sys.stdout.write("=== Agent System — KPI Dashboard ===\n")
    for d in dash:
        _print_metric(d)
    sys.stdout.write("=== Runtime Telemetry (MCP in-process) ===\n")
    for d in runtime:
        _print_metric(d)
    sys.stdout.write("=== flow retry ceiling ===\n")
    sys.stdout.write(f"  parallel  FLOW loop: max {FLOW_RETRY_CEILING} failed rounds -> Human Gate\n")
    sys.stdout.write(f"  single-agent loop  : max {FLOW_RETRY_CEILING_SINGLE} failed rounds (reflect ceiling)\n")
    sys.stdout.write(f"  handoff after {FLOW_RETRY_CEILING} parallel fails? {flow_should_handoff(FLOW_RETRY_CEILING, parallel=True)}\n")
    return 0
