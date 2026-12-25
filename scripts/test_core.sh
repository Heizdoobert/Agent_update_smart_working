#!/usr/bin/env bash
# Default agent test run: every top-level test file that imports or runs memory,
# core.truncator, cli or mcp. Fuzz files, tests/observe and the 2000-item stress
# test are left out. CI still runs everything. Extra args go to pytest.
set -euo pipefail
cd "$(dirname "$0")/.."

files=(
  # truncator
  tests/test_truncator_*.py tests/test_contracts.py tests/test_mutation_killers.py
  tests/test_property_invariants.py tests/test_runtime_invariants.py tests/test_skills.py
  tests/test_reflector_killers_r4.py tests/test_sdk_contracts.py
  # memory
  tests/test_memory*.py tests/test_approved_reader.py tests/test_db_path.py
  tests/test_dedup_regress.py tests/test_deep_path.py tests/test_distiller.py tests/test_doctor.py
  tests/test_e2e.py tests/test_e2e_ingest_search.py tests/test_graph_rebuild.py tests/test_inbox.py
  tests/test_ingestion_killers_r4.py tests/test_learn_gate.py tests/test_planners.py
  tests/test_polarity_dedup.py tests/test_recipe_checkout_scope.py tests/test_reflection_feedback.py
  tests/test_reingest_regress.py tests/test_retrieval_*.py tests/test_review_defects.py
  tests/test_rrf_fusion_order.py tests/test_sdk_ingestion.py tests/test_semantic_mutation_killers.py
  # CLI
  tests/test_cli*.py tests/test_gate2_cli_killers.py tests/test_gate2_m80_killers.py
  tests/test_installer_atomic_r6.py tests/test_metrics.py tests/test_mypy_fix.py
  tests/test_sdk_brownfield_e2e.py tests/test_sdk_installer_wizard_killers_r5.py
  tests/test_v051_safe_bootstrap.py
  # MCP
  tests/test_mcp_*.py tests/test_fault_injection.py tests/test_llm_patcher.py
  tests/test_replay_determinism.py tests/test_wiring.py
  # several of the four
  tests/test_deep_adversarial.py tests/test_gate2_remediation_killers.py
  tests/test_gate2_sdk_killers.py tests/test_integration_boundaries.py
  tests/test_misc_killers_r6.py tests/test_round16_deeper.py tests/test_round17_integration.py
  tests/test_round18_stress.py tests/test_round20_e2e.py tests/test_telemetry_session.py
  tests/test_tier1_adversarial.py tests/test_tier3_adversarial.py
)

py=.venv/bin/python
[ -x "$py" ] || py=python3
xdist=()
"$py" -c 'import xdist' 2>/dev/null && xdist=(-n auto)

# basetemp stays under /tmp: under $HOME, test_db_path.py would write the real memory.db
AGENT_SYSTEM_NO_EMBED=1 exec "$py" -m pytest -q -p no:cacheprovider \
  --basetemp="$(mktemp -d /tmp/core-tests.XXXXXX)" \
  --deselect tests/test_round18_stress.py::test_semantic_memory_2k_items \
  "${xdist[@]}" "${files[@]}" "$@"
