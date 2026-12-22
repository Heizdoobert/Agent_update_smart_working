"""Tests for the Reflection & Auto-Recipe feedback loop (Target 1 upgrade)."""
import json
import tempfile
from pathlib import Path

import pytest

from agent_system.mcp.tools import CognitiveToolsDispatcher
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.semantic import SemanticMemory, checkout_of
from agent_system.reasoning.priors import MemoryPriorEstimator
from agent_system.reasoning.transition import ActionDefinition
from agent_system.reflection.adapters.python_ast import PythonAstCritic
from agent_system.reflection.critic import CriticEngine
from agent_system.reflection.reflector import SelfReflector
from agent_system.storage.sqlite_store import SQLiteStore


@pytest.fixture
def store():
    with tempfile.TemporaryDirectory() as tmpdir:
        yield SQLiteStore(Path(tmpdir) / "feedback_loop.db")


@pytest.fixture
def memories(store):
    return SemanticMemory(store=store), EpisodicMemory(store=store)


# ── 1. Auto-Recipe End-to-End ─────────────────────────────────────────────


def test_auto_recipe_end_to_end_forbidden_import(memories):
    semantic, episodic = memories
    engine = CriticEngine([PythonAstCritic()])
    reflector = SelfReflector(
        engine,
        max_iterations=3,
        semantic=semantic,
        episodic=episodic,
        task_id="task-abc-123",
    )

    dirty_code = "import pdb\n\n\ndef calc(a: int) -> int:\n    return a * 2\n"
    res = reflector.reflect_and_patch(dirty_code)

    assert res.success is True
    assert res.patched is True
    assert res.recipe_recorded is True

    recipe = episodic.lookup_recipe("FORBIDDEN_IMPORT")
    assert recipe is not None
    assert recipe["success_count"] >= 1
    assert "FORBIDDEN_IMPORT" in recipe["recipe"]
    assert "auto_reflect" in recipe["tags"]

    items = semantic.search("FORBIDDEN_IMPORT", top_k=5)
    hit = next((i for i in items if i.source_issue_key == "FORBIDDEN_IMPORT"), None)
    assert hit is not None
    assert hit.source_task_id == "task-abc-123"


def test_auto_recipe_end_to_end_bare_except(memories):
    semantic, episodic = memories
    engine = CriticEngine([PythonAstCritic()])
    reflector = SelfReflector(
        engine,
        max_iterations=3,
        semantic=semantic,
        episodic=episodic,
        issue_key="bare_except_case",
    )

    dirty_code = "def f(x: int) -> int:\n    try:\n        return int(x)\n    except:\n        return 0\n"
    res = reflector.reflect_and_patch(dirty_code)

    assert res.success is True
    assert res.patched is True
    assert "except Exception:" in res.final_artifact
    assert res.recipe_recorded is True

    recipe = episodic.lookup_recipe("bare_except_case")
    assert recipe is not None
    assert "BARE_EXCEPT" in recipe["recipe"]

    items = semantic.search("BARE_EXCEPT", top_k=5)
    assert any(i.source_issue_key == "bare_except_case" for i in items)


# ── 2. MemoryPriorEstimator integration ───────────────────────────────────


def test_prior_estimator_reads_auto_recorded_recipe(memories):
    semantic, episodic = memories
    engine = CriticEngine([PythonAstCritic()])
    reflector = SelfReflector(
        engine,
        max_iterations=3,
        semantic=semantic,
        episodic=episodic,
        issue_key="deploy_service",
    )

    dirty_code = "import pdb\n"
    res = reflector.reflect_and_patch(dirty_code)
    assert res.success is True and res.recipe_recorded is True

    estimator = MemoryPriorEstimator(semantic_memory=semantic, episodic_memory=episodic)
    result = estimator.estimate(actions=[ActionDefinition(name="deploy_service")])

    assert "deploy_service" in result.warnings[0]["action"]
    assert result.warnings[0]["recipe"]
    assert result.cost_multipliers["deploy_service"] > 1.0
    assert result.action_bonuses["deploy_service"] < 0.0


# ── 3. Monotonic Score Guard & Rollback ───────────────────────────────────


def test_guard_rolls_back_on_new_syntax_error():
    engine = CriticEngine([PythonAstCritic()])

    def broken_patcher(artifact: str, diags: list):
        return "def f(:\n    pass\n"  # candidate with PYTHON_SYNTAX_ERROR

    reflector = SelfReflector(engine, custom_patcher=broken_patcher, max_iterations=3)
    dirty_code = "import pdb\n"
    res = reflector.reflect_and_patch(dirty_code)

    assert res.success is False
    assert "Monotonic Score Guard rollback" in res.message
    # Rolled back to the best artifact (the initial, pre-patch code)
    assert res.final_artifact == dirty_code


def test_guard_rolls_back_on_score_regression():
    engine = CriticEngine([PythonAstCritic()])

    def worse_patcher(artifact: str, diags: list):
        # Removes pdb but introduces TWO ERROR-level violations (eval + exec):
        # score drops from 70 to 40 -> monotonic regression
        return artifact.replace("import pdb", "def f() -> None:\n    eval('1')\n    exec('2')\n")

    reflector = SelfReflector(engine, custom_patcher=worse_patcher, max_iterations=3)
    dirty_code = "import pdb\n"
    res = reflector.reflect_and_patch(dirty_code)

    assert res.success is False
    assert "Monotonic Score Guard rollback" in res.message
    assert res.final_artifact == dirty_code


# ── 4. PythonAstCritic new rules ──────────────────────────────────────────


def test_bare_except_detected_and_auto_fixed():
    critic = PythonAstCritic()
    code = "def f() -> int:\n    try:\n        return 1\n    except:\n        return 0\n"

    report = critic.validate(code)
    codes = {d.code for d in report.diagnostics}
    assert "BARE_EXCEPT" in codes
    assert any(d.code == "BARE_EXCEPT" and d.severity == "ERROR" for d in report.diagnostics)

    reflector = SelfReflector(CriticEngine([critic]))
    res = reflector.reflect_and_patch(code)
    assert res.success is True
    assert "except Exception:" in res.final_artifact
    assert res.patched is True


def test_typed_except_not_flagged():
    critic = PythonAstCritic()
    code = "def f() -> int:\n    try:\n        return 1\n    except ValueError:\n        return 0\n"
    report = critic.validate(code)
    assert all(d.code != "BARE_EXCEPT" for d in report.diagnostics)


def test_mutable_default_arg_detected():
    critic = PythonAstCritic()
    code = "def f(x: list = [1, 2]) -> list:\n    return x\n"
    report = critic.validate(code)
    assert any(
        d.code == "MUTABLE_DEFAULT_ARG" and d.severity == "WARNING" for d in report.diagnostics
    )

    code_dict = "def g(opts: dict = {'a': 1}) -> dict:\n    return opts\n"
    report2 = critic.validate(code_dict)
    assert any(d.code == "MUTABLE_DEFAULT_ARG" for d in report2.diagnostics)

    # Clean function must NOT be flagged
    clean = "def ok(a: int | None = None) -> int:\n    return 1\n"
    assert all(d.code != "MUTABLE_DEFAULT_ARG" for d in critic.validate(clean).diagnostics)


# ── 5. MCP wiring ─────────────────────────────────────────────────────────


def test_mcp_tool_agent_reflect_without_task_or_issue_key(store, tmp_path):
    dispatcher = CognitiveToolsDispatcher(root_path=tmp_path)
    dispatcher._store = store
    result = dispatcher.dispatch(
        "agent_reflect",
        {"code": "import pdb\n", "max_iterations": 3},
    )
    # N3: agent_reflect returns a structured JSON payload (not a bare artifact).
    payload = json.loads(result)
    assert payload["success"] is True
    assert payload["recipe_recorded"] is True
    assert payload["status"] == "PASS"
    assert "pdb" not in payload["artifact"] or "[Self-Reflection" in payload["artifact"]

    # D4: with no explicit issue_key, the recipe key is DERIVED from the top
    # ERROR diagnostic (FORBIDDEN_IMPORT) and a real recovery_recipes row must
    # exist with the auto_reflect linkage tag.
    episodic = EpisodicMemory(store=store, checkout=checkout_of(tmp_path))
    recipe = episodic.lookup_recipe("FORBIDDEN_IMPORT")
    assert recipe is not None
    assert recipe["success_count"] >= 1
    assert "FORBIDDEN_IMPORT" in recipe["recipe"]
    assert "auto_reflect" in recipe["tags"]


def test_mcp_tool_agent_reflect_with_task_and_issue_key(store, tmp_path):
    dispatcher = CognitiveToolsDispatcher(root_path=tmp_path)
    dispatcher._store = store
    result = dispatcher.dispatch(
        "agent_reflect",
        {
            "code": "import pdb\n",
            "task_id": "mcp-task-77",
            "issue_key": "mcp_pdb_case",
        },
    )
    # N3: structured JSON contract (same shape as the no-issue_key variant).
    payload = json.loads(result)
    assert payload["success"] is True
    assert payload["recipe_recorded"] is True
    assert "pdb" not in payload["artifact"] or "[Self-Reflection" in payload["artifact"]

    episodic = EpisodicMemory(store=store, checkout=checkout_of(tmp_path))
    recipe = episodic.lookup_recipe("mcp_pdb_case")
    assert recipe is not None and recipe["success_count"] >= 1

    semantic = SemanticMemory(store=store)
    items = semantic.search("FORBIDDEN_IMPORT", top_k=5)
    assert any(i.source_task_id == "mcp-task-77" for i in items)


# ── 6. N1: bare-except patch must not corrupt a trailing comment ───────────


def test_bare_except_patch_preserves_trailing_comment():
    """The `except:` token is fixed, but the lookalike `except:` in the comment
    must survive untouched (anchored to diag.column, not a blind re.sub)."""
    engine = CriticEngine([PythonAstCritic()])
    reflector = SelfReflector(engine, max_iterations=3)

    code = (
        "def f() -> int:\n"
        "    try:\n"
        "        return 1\n"
        "    except:  # note: except: catches all\n"
        "        return 0\n"
    )
    res = reflector.reflect_and_patch(code)

    assert res.success is True
    assert res.patched is True
    fixed = "except Exception:" in res.final_artifact
    assert fixed, "the real bare `except:` clause must be fixed"
    # The comment's lookalike `except:` (with "catches all") must be intact.
    assert "# note: except: catches all" in res.final_artifact
    # Exactly one `except Exception:` and no double-patched lookalike.
    assert res.final_artifact.count("except Exception:") == 1
    import ast

    ast.parse(res.final_artifact)
