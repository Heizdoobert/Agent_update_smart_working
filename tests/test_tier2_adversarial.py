"""Tier 2 Adversarial Audit — 8 subsystems (metrics, session, config_rules,
distiller, skills registry, wizard, cli, scratchpad).

Each test asserts CORRECT behavior. FAILED => real defect; PASSED => holds up.
Run: python -m pytest tests/test_tier2_adversarial.py -v
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest


# ═══════════════════════════════════════════════════════════════════════════
# T2.1 Metrics — zero-value vs no-data conflation
# ═══════════════════════════════════════════════════════════════════════════

def test_context_usage_pct_zero_tokens_is_valid_not_no_data():
    """tokens_used=0 is a VALID measurement (empty context) — must be 'safe',
    not 'no_data'. The caller explicitly passed 0, so we have data."""
    from agent_system.metrics import context_usage_pct
    m = context_usage_pct(0, 256_000)
    assert m.level == "safe", (
        f"BUG: context_usage_pct(0, 256000) returned level='{m.level}'. "
        f"tokens_used=0 is a valid value, not 'no_data'. "
        f"Action: '{m.action}'"
    )
    assert m.value == 0.0, f"expected 0.0%, got {m.value}"


def test_context_usage_pct_none_is_no_data():
    """tokens_used=None means 'caller didn't measure' — correctly no_data."""
    from agent_system.metrics import context_usage_pct
    m = context_usage_pct(None, 256_000)
    assert m.level == "no_data"


def test_kv_cache_hit_rate_zero_hits_is_critical_not_no_data():
    """0 hits out of 100 requests = 0% hit rate = CRITICAL, not 'no_data'.
    A caller that measured 0 hits has real (bad) data."""
    from agent_system.metrics import kv_cache_hit_rate
    m = kv_cache_hit_rate(0, 100)
    assert m.level == "critical", (
        f"BUG: kv_cache_hit_rate(0, 100) returned level='{m.level}'. "
        f"0/100 = 0% hit rate is a real critical problem, not 'no_data'."
    )
    assert m.value == 0.0


def test_kv_cache_hit_rate_none_is_no_data():
    from agent_system.metrics import kv_cache_hit_rate
    m = kv_cache_hit_rate(None, None)
    assert m.level == "no_data"


# ═══════════════════════════════════════════════════════════════════════════
# T2.2 Session — NaN/Inf sanitization in JSON persistence
# ═══════════════════════════════════════════════════════════════════════════

def test_session_sanitize_floats_replaces_nan_and_inf(tmp_path):
    """Session data containing float('nan') or float('inf') must survive
    JSON serialization (json.dumps(..., allow_nan=False) would crash)."""
    from agent_system.core.session import _sanitize_floats
    obj = {"a": float("nan"), "b": float("inf"), "c": float("-inf"), "d": 1.5, "e": [float("nan")]}
    clean = _sanitize_floats(obj)
    assert clean["a"] == 0.0
    assert clean["b"] == 0.0
    assert clean["c"] == 0.0
    assert clean["d"] == 1.5
    assert clean["e"][0] == 0.0
    # Must be JSON-serializable without allow_nan.
    json.dumps(clean, allow_nan=False)  # raises if any NaN/Inf remain


def test_session_token_usage_accumulates_correctly(tmp_path):
    """Two record_token_usage calls must accumulate, not overwrite."""
    from agent_system.core.session import SessionManager
    from agent_system.storage.sqlite_store import SQLiteStore

    store = SQLiteStore(db_path=tmp_path / "sess.db")
    mgr = SessionManager(store=store)
    sid = "test-session"

    r1 = mgr.record_token_usage(sid, out_bytes=4000, tool_name="search")
    assert r1["total_bytes"] == 4000
    assert r1["tool_calls"] == 1

    r2 = mgr.record_token_usage(sid, out_bytes=2000, tool_name="plan")
    assert r2["total_bytes"] == 6000, f"BUG: expected 6000 cumulative, got {r2['total_bytes']}"
    assert r2["tool_calls"] == 2
    assert r2["by_tool"]["search"]["bytes"] == 4000
    assert r2["by_tool"]["plan"]["bytes"] == 2000


# ═══════════════════════════════════════════════════════════════════════════
# T2.3 ConfigRules — PluginManifest name with hyphen (common in practice)
# ═══════════════════════════════════════════════════════════════════════════

def test_plugin_manifest_critic_rejects_non_identifier_name_by_design():
    """The critic REJECTs non-Python-identifier plugin names BY DESIGN:
    registry.py uses manifest.name as a Python module name for dynamic import,
    so an invalid identifier would break loading. This is enforced by the
    existing test_config_rules_critic.py (name '123-bad-name!' -> REJECT).
    So this is CORRECT behavior, not a bug — recorded here so the audit
    does not misclassify it as a false-positive critic defect.
    """
    from agent_system.reflection.adapters.config_rules import PluginManifestCritic
    critic = PluginManifestCritic()
    report = critic.validate({"name": "my-project", "version": "1.0.0"})
    # By design: non-identifier name is flagged (it would break module import).
    assert any(d.code == "INVALID_NAME_IDENTIFIER" for d in report.diagnostics)


def test_plugin_manifest_critic_rejects_bad_version():
    from agent_system.reflection.adapters.config_rules import PluginManifestCritic
    critic = PluginManifestCritic()
    report = critic.validate({"name": "good", "version": "v1.0.0"})
    codes = {d.code for d in report.diagnostics}
    assert "INVALID_VERSION_FORMAT" in codes, f"expected INVALID_VERSION_FORMAT, got {codes}"


def test_markdown_rules_critic_rejects_unclosed_fence():
    from agent_system.reflection.adapters.config_rules import MarkdownRulesCritic
    critic = MarkdownRulesCritic()
    bad = "# Rules\n\n```python\nprint('hi')"  # unclosed fence
    report = critic.validate(bad)
    assert any(d.code == "UNCLOSED_CODE_FENCE" for d in report.diagnostics)
    assert report.verdict.status.value == "REJECT"


# ═══════════════════════════════════════════════════════════════════════════
# T2.4 Distiller — tie-breaking and empty inputs
# ═══════════════════════════════════════════════════════════════════════════

def test_distiller_benchmark_tie_break_prefers_compact():
    """When two candidates have the same score, the one with FEWER tokens wins."""
    from agent_system.distillation.distiller import DistillationEngine, PromptCandidate

    eng = DistillationEngine()
    c1 = PromptCandidate(prompt_id="verbose", system_prompt="x " * 100, token_estimate=100)
    c2 = PromptCandidate(prompt_id="compact", system_prompt="x", token_estimate=5)

    def evaluator(cand, case):
        return 1.0  # both score 1.0

    winner = eng.benchmark_and_optimize([c1, c2], [{"q": "a"}], evaluator)
    assert winner.prompt_id == "compact", (
        f"BUG: tie-break should prefer lower token count. Got '{winner.prompt_id}' "
        f"(tokens={winner.token_estimate}) instead of 'compact' (tokens=5)."
    )


def test_distiller_extract_examples_respects_max():
    from agent_system.distillation.distiller import DistillationEngine
    from agent_system.core.contracts import TraceRecord

    eng = DistillationEngine()
    for i in range(10):
        eng.record_trace(TraceRecord(
            task_id=f"t{i}", step_index=0, action="a", observation="o",
            reward=0.9, done=True, timestamp=float(i),
        ))
    examples = eng.extract_distilled_examples(min_reward=0.5, max_examples=3)
    assert len(examples) == 3, f"expected 3, got {len(examples)}"


def test_distiller_benchmark_empty_candidates_raises():
    from agent_system.distillation.distiller import DistillationEngine
    eng = DistillationEngine()
    with pytest.raises(ValueError, match="No prompt candidates"):
        eng.benchmark_and_optimize([], [{"q": "a"}], lambda c, d: 1.0)


# ═══════════════════════════════════════════════════════════════════════════
# T2.5 Skills Registry — malformed frontmatter, symlink safety
# ═══════════════════════════════════════════════════════════════════════════

def test_skills_parse_frontmatter_no_crash_on_malformed():
    """Malformed frontmatter (no closing ---) must not crash."""
    from agent_system.skills.registry import parse_markdown_frontmatter
    bad = "---\nname: test\nversion: 1.0.0\n# body without closing ---"
    meta, body = parse_markdown_frontmatter(bad)
    # Should return gracefully (either empty meta or partial), not raise.
    assert isinstance(meta, dict)


def test_skills_search_no_crash_on_empty_registry(tmp_path):
    """Searching a registry with no registered skills must return [], not raise."""
    from agent_system.skills.registry import SkillRegistry
    reg = SkillRegistry(allowed_roots=[str(tmp_path)])
    results = reg.search_skills("anything")
    assert results == [], f"expected [] for empty registry, got {results}"


# ═══════════════════════════════════════════════════════════════════════════
# T2.6 Wizard — is_needed idempotency
# ═══════════════════════════════════════════════════════════════════════════

def test_wizard_is_needed_false_when_manifest_exists(tmp_path):
    from agent_system.sdk.wizard import OnboardingWizard
    (tmp_path / "agent_plugin.json").write_text("{}")
    wiz = OnboardingWizard(target_dir=tmp_path)
    assert wiz.is_needed() is False, "BUG: manifest exists but is_needed()=True"


def test_wizard_is_needed_true_when_bare(tmp_path):
    from agent_system.sdk.wizard import OnboardingWizard
    wiz = OnboardingWizard(target_dir=tmp_path)
    assert wiz.is_needed() is True, "BUG: bare dir but is_needed()=False"
