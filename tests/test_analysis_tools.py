"""Manual operations and machine callers execute the same frozen analytical tools."""

import copy
from pathlib import Path

import pytest
from conftest import ScriptedProvider
from fastapi.testclient import TestClient

from eda_agent.fixtures import credit_bundle
from portfolio.config import Catalog
from portfolio.contracts import Plan
from portfolio.data import Repository
from portfolio.service import Application
from portfolio.web import create_app


@pytest.fixture(scope="module")
def tool_app(tmp_path_factory):
    root = Path(__file__).resolve().parents[1]
    app = Application(
        Repository(tmp_path_factory.mktemp("tools") / "workspace.sqlite", Catalog()),
        ScriptedProvider(),
        root=root,
    )
    app.upload(credit_bundle("S1"))
    yield app
    app.checkpoint_conn.close()
    app.repo.db.close()


@pytest.mark.parametrize(
    "operation",
    [
        {"kind": "sample", "limit": 7},
        {"kind": "discover_segments"},
        {"kind": "consecutive_deterioration"},
        {"kind": "early_warning"},
        {"kind": "partner_diagnostics"},
        {"kind": "economic_availability"},
    ],
)
def test_manual_and_sessionless_operation_have_identical_artifacts(
    tool_app, monkeypatch, operation
):
    from portfolio.analysis_tools import AnalysisToolCall

    monkeypatch.setenv("EDA_MVP_ENABLED", "1")
    app = tool_app
    state = app.new_session()
    before = copy.deepcopy(app.session(state["id"]))
    traces = app.repo.db.execute("select count(*) from traces").fetchone()[0]
    machine = app.analysis_tools.run(
        AnalysisToolCall(
            plan=Plan.model_validate(state["plan"]),
            snapshot_id=state["snapshot_id"],
            operation=operation,
        )
    )
    assert app.session(state["id"]) == before
    assert app.repo.db.execute("select count(*) from traces").fetchone()[0] == traces
    assert app.provider.payloads == []
    manual = app.turn(state["id"], "UI operation", proposal=operation)
    assert manual["kind"] == operation["kind"], manual
    assert manual["data"] == machine["data"]
    if operation["kind"] == "discover_segments":
        assert machine["data"]["rows"]


def test_calculation_and_comparison_use_same_engine(tool_app):
    from portfolio.analysis_tools import AnalysisToolCall

    app = tool_app
    state = app.new_session()
    plan = Plan(metrics=["npl30_4mob"], mature_only=True)
    direct = app.analyze(state["id"], plan)
    machine = app.analysis_tools.run(
        AnalysisToolCall(
            plan=plan,
            snapshot_id=state["snapshot_id"],
            operation={"kind": "analysis", "actions": []},
        )
    )
    assert machine["data"] == direct["analysis"]
    plan.period_to = "2026-04-01"
    checked = app.analysis_tools.run(
        AnalysisToolCall(
            plan=plan,
            snapshot_id=state["snapshot_id"],
            operation={
                "kind": "anomaly",
                "action": "run",
                "rule": {
                    "metric": "npl30_4mob",
                    "op": "absolute_increase_gt",
                    "steps": 1,
                    "threshold": 0,
                    "min_sample": 200,
                },
            },
        )
    )
    assert checked["data"]["rule"]["steps"] == 1
    assert all(len(row["values"]) == 2 for row in checked["data"]["rows"])
    compared = app.analysis_tools.run(
        AnalysisToolCall(
            plan=plan,
            snapshot_id=state["snapshot_id"],
            operation={"kind": "comparison", "months_back": 1, "min_sample": 200},
        )
    )
    expected = app.compare(
        plan.model_copy(update={"snapshot_id": state["snapshot_id"]}),
        __import__("portfolio.contracts", fromlist=["ComparisonRequest"]).ComparisonRequest(
            kind="comparison", months_back=1, min_sample=200
        ),
    )
    for key in ("rows", "from", "to"):
        assert compared["data"][key] == expected[key]


def test_budgets_and_readonly_allowlist_fail_without_session_writes(tool_app):
    from portfolio.analysis_tools import AnalysisToolCall

    app = tool_app
    plan = Plan(metrics=["npl30_4mob"])
    sessions = app.sessions()
    definitions = copy.deepcopy(app.repo.objects("monitor"))
    before = app.repo.db.execute("select count(*) from analysis_artifacts").fetchone()[0]
    for op in [
        {"kind": "monitor_rule", "action": "activate", "monitor_id": "missing"},
        {
            "kind": "anomaly",
            "action": "save_rule",
            "name": "unwanted",
            "rule": {"metric": "npl30_4mob", "op": "gt", "threshold": 0.1},
        },
        {"kind": "sql", "sql": "select 1", "explanation": "test"},
    ]:
        with pytest.raises(ValueError):
            AnalysisToolCall(plan=plan, operation=op)
    with pytest.raises(ValueError):
        AnalysisToolCall(
            plan=plan, operation={"kind": "sample", "limit": 20}, budget={"max_rows": 5}
        )
    with pytest.raises(ValueError):
        AnalysisToolCall(
            plan=plan, operation={"kind": "discover_segments"}, budget={"max_candidates": 1}
        )
    with pytest.raises(ValueError):
        app.analysis_tools.run(
            AnalysisToolCall(
                plan=plan, operation={"kind": "analysis", "actions": []}, budget={"max_rows": 1}
            )
        )
    assert app.repo.db.execute("select count(*) from analysis_artifacts").fetchone()[0] == before
    assert app.sessions() == sessions and app.repo.objects("monitor") == definitions
    assert app.provider.payloads == []


def test_http_tools_and_frozen_snapshot_survive_upload(tool_app, monkeypatch):
    monkeypatch.setenv("EDA_MVP_ENABLED", "1")
    app = tool_app
    snapshot = app.archive.latest()
    request = {
        "plan": Plan(metrics=["npl30_4mob"], mature_only=True).model_dump(),
        "snapshot_id": snapshot,
        "operation": {"kind": "analysis", "actions": []},
    }
    session_count = len(app.sessions())
    with TestClient(create_app(app)) as client:
        catalog = client.get("/api/analysis-tools").json()
        assert catalog["business_effects"] == []
        assert "operation" in catalog["input_schema"]["properties"]
        first = client.post("/api/analysis-tools/run", json=request)
        assert first.status_code == 200, first.text
        frozen = copy.deepcopy(first.json()["data"])
        app.upload(credit_bundle("S2"))
        repeated = client.post("/api/analysis-tools/run", json=request)
        assert repeated.json()["data"] == frozen
        assert frozen["snapshot_id"] != app.archive.latest()
        assert app.archive.artifact(frozen["analysis_id"]) == frozen
        assert len(app.sessions()) == session_count
        refused = client.post(
            "/api/analysis-tools/run",
            json=request | {"operation": {"kind": "monitor_rule", "action": "activate"}},
        )
        assert refused.status_code == 422
    assert app.provider.payloads == []


def test_tool_actions_preserve_untouched_slots_and_reject_conflicting_pins(tool_app):
    from portfolio.analysis_tools import AnalysisToolCall

    app = tool_app
    snapshot = app.archive.latest()
    state = app.new_session()
    before = copy.deepcopy(app.session(state["id"]))
    plan = Plan(metrics=["npl30_4mob"], mature_only=True, period_from="2026-01-01")
    result = app.analysis_tools.run(
        {
            "plan": plan.model_dump(),
            "snapshot_id": snapshot,
            "operation": {
                "kind": "analysis",
                "actions": [
                    {
                        "type": "filter",
                        "field": "channel",
                        "mode": "set",
                        "conditions": [{"field": "channel", "op": "eq", "value": "pos"}],
                    }
                ],
            },
        }
    )
    changed = Plan.model_validate(result["plan"])
    assert changed.metrics == plan.metrics
    assert changed.period_from == plan.period_from and changed.mature_only
    assert changed.filters[0].value == "pos"
    assert app.session(state["id"]) == before
    pinned = changed.model_copy(update={"snapshot_id": snapshot})
    assert result["data"] == app.engine.run(pinned)
    with pytest.raises(ValueError, match="snapshot_id"):
        AnalysisToolCall(plan=pinned, snapshot_id="another", operation={"kind": "sample"})


def test_disabled_discovery_remains_disabled_for_machine_callers(tool_app, monkeypatch):
    monkeypatch.setenv("EDA_MVP_ENABLED", "0")
    app = tool_app
    descriptor = next(
        x for x in app.analysis_tools.catalog()["operations"] if x["kind"] == "discover_segments"
    )
    assert descriptor["enabled"] is False
    with pytest.raises(ValueError, match="disabled"):
        app.analysis_tools.run(
            {
                "plan": Plan(metrics=["npl30_4mob"]).model_dump(),
                "operation": {"kind": "discover_segments"},
            }
        )
    assert app.provider.payloads == []
