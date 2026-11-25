"""True RED gate until a REAL application adapter and source-row fixtures exist.

Codex implements `eda_agent.scenario_runner.run_scenario(setup, steps)` using
actual existing services and deterministic offline planner, NOT fixture-specific
return values. Only inputs, never `expect`, are supplied to the application.
"""
from pathlib import Path
import importlib
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CASES = sorted((ROOT / "scenarios/presentation/mvp").glob("*.yaml"))

def check_subset(actual, expected, field="$",):
    if isinstance(expected, dict):
        assert isinstance(actual, dict), f"{field}: actual not mapping: {actual!r}"
        for key, value in expected.items():
            assert key in actual, f"{field}: missing {key!r}"
            check_subset(actual[key], value, f"{field}.{key}")
    elif isinstance(expected, (int, float)) and not isinstance(expected, bool):
        assert isinstance(actual, (int, float)) and not isinstance(actual, bool)
        assert actual == pytest.approx(expected, abs=1e-8, rel=1e-8), field
    else:
        assert actual == expected, f"{field}: {actual!r} != {expected!r}"

@pytest.mark.parametrize("case_path", CASES, ids=[p.stem for p in CASES])
def test_mvp_presentation(case_path: Path):
    case = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    try:
        runner = importlib.import_module("eda_agent.scenario_runner")
    except ImportError:
        pytest.fail(
            "MVP presentation gate BLOCKED: implement adapter-backed "
            "eda_agent.scenario_runner with real seeded source-row fixtures. "
            "Never replace with YAML-only validation or hard-coded expectations."
        )
    observed = runner.run_scenario(
        setup={"fixture": case["fixture"], "snapshot": case["snapshot"]},
        steps=[{"type": s["type"], "input": s["input"]} for s in case["steps"]],
    )
    assert isinstance(observed, list) and len(observed) == len(case["steps"])
    for i, (step, actual) in enumerate(zip(case["steps"], observed)):
        check_subset(actual, step["expect"], f"{case['id']}.steps[{i}]")
