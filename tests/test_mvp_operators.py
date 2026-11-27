"""Independent service-level checks, not presentation expectation echoes."""

import copy

import pytest
from conftest import ScriptedProvider

from eda_agent.fixtures import credit_bundle
from portfolio.config import Catalog
from portfolio.contracts import validate_request
from portfolio.data import Repository
from portfolio.service import Application


@pytest.fixture
def mvp(tmp_path, monkeypatch):
    monkeypatch.setenv("EDA_MVP_ENABLED", "1")
    app = Application(Repository(tmp_path / "mvp.sqlite", Catalog()), ScriptedProvider())
    app.upload(credit_bundle("S1"))
    yield app
    app.checkpoint_conn.close()
    app.repo.db.close()


def execute(app, sid, request):
    result = app.turn(sid, "test analytical request", proposal=request)
    assert result["kind"] != "error", result
    return result


def test_sample_preserves_scope_and_full_metric(mvp):
    sid = mvp.new_session()["id"]
    before = mvp.session(sid)["plan"]
    result = execute(mvp, sid, {"kind": "sample", "limit": 7, "columns": ["loan_id", "score"]})[
        "data"
    ]
    assert len(result["rows"]) == 7
    assert result["eligible_count"] > 7
    assert result["truncated"]
    assert mvp.session(sid)["plan"] == before
    assert (
        execute(mvp, sid, {"kind": "sample", "limit": 7, "columns": ["loan_id", "score"]})["data"][
            "rows"
        ]
        == result["rows"]
    )
    with pytest.raises(ValueError):
        validate_request({"kind": "sample", "limit": 101})
    bad = mvp.turn(sid, "bad", proposal={"kind": "sample", "columns": ["days_past_due"]})
    assert bad["kind"] == "error"


def test_discovery_guardrails_and_components(mvp):
    sid = mvp.new_session()["id"]
    r = execute(mvp, sid, {"kind": "discover_segments"})["data"]
    assert r["rows"]
    row = r["rows"][0]
    assert row["sample_n"] >= 200 and row["comparison_n"] >= 200
    assert row["metric_value"] == pytest.approx(row["numerator"] / row["denominator"])
    assert row["excess_bad_exposure"] == pytest.approx(
        row["numerator"] - row["benchmark"] * row["denominator"]
    )
    assert r["search_space"]["candidate_count"] <= 100
    assert row["uncertainty"]["seed"] == 42
    assert r["multiple_testing_policy"] == "exploratory_no_significance"
    again = execute(mvp, sid, {"kind": "discover_segments"})["data"]
    assert r == again
    bad = mvp.turn(sid, "oversized", proposal={"kind": "discover_segments", "max_candidates": 1})
    assert bad["kind"] == "error"
    snapshot = r["snapshot_id"]
    execute(
        mvp,
        sid,
        {
            "kind": "segment",
            "action": "save",
            "analysis_id": r["analysis_id"],
            "row": 0,
            "name": "saved",
        },
    )["data"]
    frozen = copy.deepcopy(mvp.archive.artifact(r["analysis_id"]))
    mvp.upload(credit_bundle("S2"))
    assert mvp.archive.artifact(r["analysis_id"]) == frozen
    assert mvp.archive.segment("saved", 1)["expression"] == row["predicate"]
    assert snapshot != mvp.archive.latest()


def test_early_warning_never_fills_observed_mob4(mvp):
    sid = mvp.new_session()["id"]
    result = execute(mvp, sid, {"kind": "early_warning"})["data"]
    assert result["rows"]
    assert result["forecast_status"] == "unavailable"
    for row in result["rows"]:
        assert row["current_mob"] == row["reference_mob"]
        assert row["npl30_4mob"]["value"] is None
        assert row["npl30_4mob"]["status"] == "IMMATURE_COHORT"
        assert row["early_metric"]["status"] == "AVAILABLE"


def test_trend_four_points_and_partner_missing_economics(mvp):
    sid = mvp.new_session()["id"]
    result = execute(mvp, sid, {"kind": "consecutive_deterioration"})["data"]
    flagged = [r for r in result["rows"] if r["is_consecutive_deterioration"]]
    assert flagged and len(flagged[0]["values"]) == 4 and len(flagged[0]["deltas"]) == 3
    result = execute(mvp, sid, {"kind": "partner_diagnostics"})["data"]
    assert result["rows"]
    for row in result["rows"]:
        assert row["economic_status"] == "UNAVAILABLE" and row["missing_inputs"]
        if row.get("decomposition") and row["decomposition"]["status"] == "AVAILABLE":
            d = row["decomposition"]
            assert d["mix"] + d["within"] == pytest.approx(d["total_change"])


def test_monitor_durable_deduplicated_and_recovery(tmp_path):
    provider = ScriptedProvider()
    path = tmp_path / "monitor.sqlite"
    app = Application(Repository(path, Catalog()), provider)
    app.upload(credit_bundle("S0"))
    sid = app.new_session()["id"]
    req = {
        "kind": "monitor_rule",
        "action": "draft",
        "name": "risk",
        "predicate": [
            {"field": "channel", "op": "eq", "value": "partner"},
            {"field": "score", "op": "gte", "value": 500},
            {"field": "score", "op": "lt", "value": 550},
        ],
    }
    draft = execute(app, sid, req)["data"]
    execute(
        app, sid, {"kind": "monitor_rule", "action": "activate", "monitor_id": draft["monitor_id"]}
    )
    assert not app.monitoring.alerts()
    app.upload(credit_bundle("S1"))
    snapshot = app.archive.latest()
    assert len(app.monitoring.alerts()) == 1
    triggered = app.monitoring.alerts()[0]["evaluation"]
    assert triggered["change_type"] == "HISTORY_REVISED"
    assert triggered["periods"] == [f"2026-{n:02d}-01" for n in range(1, 5)]
    app.monitoring.evaluate(snapshot)
    assert len(app.monitoring.alerts()) == 1
    app.checkpoint_conn.close()
    app.repo.db.close()
    app = Application(Repository(path, Catalog()), provider)
    app.monitoring.evaluate(snapshot)
    assert len(app.monitoring.alerts()) == 1
    app.upload(credit_bundle("S2"))
    assert [a["type"] for a in app.monitoring.alerts()].count("recovered") == 1
    assert not provider.payloads
    app.checkpoint_conn.close()
    app.repo.db.close()


def test_discovery_reconciles_to_independent_atomic_rows(mvp):
    sid = mvp.new_session()["id"]
    data = execute(
        mvp,
        sid,
        {
            "kind": "discover_segments",
            "features": ["channel", "score", "product", "new_repeat"],
            "multiple_test_policy": "bonferroni_hoeffding",
        },
    )["data"]
    top = data["rows"][0]
    assert top["segment_ref"] == "partner_score_500_550@1"
    assert top["adjusted_p"] <= data["alpha"]
    c = mvp.repo.catalog
    source = mvp.archive.snapshot(data["snapshot_id"])["sources"]
    loans = [
        r
        for r in source["loans"]
        if r[c.col("channel")] == "partner"
        and 500 <= r[c.col("score")] < 550
        and r[c.col("origination_date")] < "2026-05-01"
    ]
    expected_denominator = sum(r[c.col("original_principal_amount")] / 100 for r in loans)
    expected_numerator = 0
    from portfolio.data import add_month

    for loan in loans:
        target = add_month(loan[c.col("origination_date")], 4)
        obs = next(
            r
            for r in source["monthly"]
            if r[c.col("loan_id", "monthly")] == loan[c.col("loan_id")]
            and r[c.col("snapshot_date", "monthly")].startswith(target[:7])
        )
        if obs[c.col("days_past_due", "monthly")] >= 30:
            expected_numerator += obs[c.col("principal_balance", "monthly")] / 100
    assert top["numerator"] == expected_numerator
    assert top["denominator"] == expected_denominator
    assert top["sample_n"] == len(loans)
    assert top["comparison_n"] >= 200
    assert any(
        row["reason"] == "INSUFFICIENT_SAMPLE"
        and any(p["value"] == "noisy" for p in row["predicate"])
        for row in data["excluded_candidates"]
    )
    attribution = data["change_attribution"]
    assert attribution["status"] == "AVAILABLE"
    assert attribution["mix"] + attribution["within"] == pytest.approx(attribution["total_change"])
    assert sum(c["contribution"] for c in attribution["components"]) == pytest.approx(
        attribution["total_change"]
    )
    assert sum(c["n_start"] for c in attribution["components"]) == sum(
        r[c.col("origination_date")] == "2026-01-01" for r in source["loans"]
    )
    overlap = data["overlap"]
    assert overlap["union_sample_n"] <= sum(r["sample_n"] for r in data["rows"][:5])
    assert overlap["union_numerator"] <= overlap["portfolio_numerator"]
    assert overlap["intersection_counts"][0][0] == top["sample_n"]


def test_empty_young_scope_and_exact_score_boundaries(mvp):
    from portfolio.operators import matches

    predicate = [
        {"field": "score", "op": "gte", "value": 500},
        {"field": "score", "op": "lt", "value": 550},
    ]
    assert matches({"score": 500}, predicate)
    assert not matches({"score": 550}, predicate)
    assert not matches({"score": None}, predicate)
    sid = mvp.new_session()["id"]
    data = execute(
        mvp,
        sid,
        {
            "kind": "discover_segments",
            "actions": [{"type": "window", "period_from": "2026-07-01", "period_to": "2026-07-01"}],
        },
    )["data"]
    assert data["rows"] == []
    assert data["source_exclusions"]["IMMATURE_COHORT"] > 0


def test_snapshot_context_survives_upload_until_explicit_refresh(mvp):
    sid = mvp.new_session()["id"]
    original = mvp.session(sid)["snapshot_id"]
    accepted = mvp.session(sid)["plan"]
    mvp.upload(credit_bundle("S2"))
    sample = execute(mvp, sid, {"kind": "sample"})["data"]
    assert sample["snapshot_id"] == original
    assert mvp.session(sid)["plan"] == accepted
    explicit = execute(mvp,sid,{"kind":"sample","snapshot_id":mvp.archive.latest(),"actions":[{"type":"filter","mode":"set","field":"channel","conditions":[{"field":"channel","op":"eq","value":"partner"}]}]})["data"]
    assert explicit["snapshot_id"]==mvp.archive.latest()
    assert mvp.session(sid)["snapshot_id"]==original and mvp.session(sid)["plan"]==accepted
    fresh = execute(mvp, sid, {"kind": "analysis", "actions": []})["analysis"]
    assert fresh["snapshot_id"] == mvp.archive.latest() != original
    assert mvp.session(sid)["plan"] == accepted
    assert mvp.archive.artifact(sample["analysis_id"]) == sample


def test_application_samples_and_saved_segment_revision(mvp):
    sid = mvp.new_session()["id"]
    execute(
        mvp,
        sid,
        {
            "kind": "analysis",
            "actions": [{"type": "metrics", "mode": "replace", "ids": ["approval_rate"]}],
        },
    )
    sample = execute(mvp, sid, {"kind": "sample", "limit": 11})["data"]
    assert sample["grain"] == "application"
    assert len(sample["rows"]) == 11 and "application_id" in sample["rows"][0]
    result = execute(mvp, sid, {"kind": "discover_segments", "metric": "npl30_4mob"})["data"]
    saved = execute(
        mvp,
        sid,
        {
            "kind": "segment",
            "action": "save",
            "analysis_id": result["analysis_id"],
            "name": "versioned",
        },
    )["data"]
    before = mvp.session(sid)["revision"]
    opened = execute(
        mvp, sid, {"kind": "segment", "action": "open_saved", "name": "versioned", "version": 1}
    )
    assert opened["session_revision"] == before + 1
    assert opened["analysis"]["snapshot_id"] == result["snapshot_id"]
    assert opened["plan"]["filters"] == saved["expression"]


def test_pending_snapshot_event_replays_after_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("EDA_MVP_ENABLED", "1")
    path = tmp_path / "replay.sqlite"
    app = Application(Repository(path, Catalog()), ScriptedProvider())
    app.upload(credit_bundle("S0"))
    sid = app.new_session()["id"]
    draft = execute(
        app,
        sid,
        {
            "kind": "monitor_rule",
            "action": "draft",
            "name": "replay",
            "predicate": [
                {"field": "channel", "op": "eq", "value": "partner"},
                {"field": "score", "op": "gte", "value": 500},
                {"field": "score", "op": "lt", "value": 550},
            ],
        },
    )["data"]
    execute(
        app, sid, {"kind": "monitor_rule", "action": "activate", "monitor_id": draft["monitor_id"]}
    )
    # Simulate process exit after source commit but before consuming its event.
    meta = app.repo.upload(credit_bundle("S1"))
    assert not app.monitoring.alerts()
    app.checkpoint_conn.close()
    app.repo.db.close()
    app = Application(Repository(path, Catalog()), ScriptedProvider())
    assert len(app.monitoring.alerts()) == 1
    assert app.monitoring.alerts()[0]["snapshot_id"] == meta["snapshot_id"]
    app.monitoring.drain()
    assert len(app.monitoring.alerts()) == 1
    app.checkpoint_conn.close()
    app.repo.db.close()


def test_followup_planner_receives_bounded_evidence_and_no_raw_samples(mvp, monkeypatch):
    import json

    from portfolio.mvp_contracts import DiscoveryRequest
    from portfolio.provider import GigaProvider, Operation

    sid = mvp.new_session()["id"]
    result = execute(mvp, sid, {"kind": "discover_segments"})["data"]
    mvp.knowledge.refresh()
    payload = mvp._payload(sid, "Исследуй худший сегмент")
    assert payload["operator_result"]["rows"][0]["predicate"] == result["rows"][0]["predicate"]
    assert len(json.dumps(payload["operator_result"], ensure_ascii=False).encode()) < 10000
    provider = GigaProvider(mvp.trace)
    calls = []

    def call(payload, cls, stage, policy=None, max_tokens=None):
        calls.append((stage, payload))
        if cls is Operation:
            return Operation(operation="discover_segments")
        assert cls is DiscoveryRequest
        assert (
            payload["_context"]["operator_result"]["rows"][0]["numerator"]
            == result["rows"][0]["numerator"]
        )
        return DiscoveryRequest(kind="discover_segments")

    monkeypatch.setattr(provider, "_call", call)
    proposal = provider.propose(payload)
    assert proposal.kind == "discover_segments"
    assert [stage for stage, payload in calls] == ["route", "parameters_discover_segments"]
    execute(mvp, sid, {"kind": "sample", "limit": 3})
    after = mvp._payload(sid, "Покажи ещё")
    assert after["operator_result"]["raw_rows_omitted"]
    assert "rows" not in after["operator_result"]
    assert after["segment_result"]["analysis_id"] == result["analysis_id"]


def test_model_cannot_activate_unreviewed_monitor(mvp):
    sid = mvp.new_session()["id"]
    draft = execute(
        mvp, sid, {"kind": "monitor_rule", "action": "draft", "name": "review required"}
    )["data"]
    mvp.knowledge.refresh()
    accepted = mvp.session(sid)["plan"]
    mvp.provider.queue.append(
        {"kind": "monitor_rule", "action": "activate", "monitor_id": draft["monitor_id"]}
    )
    rejected = mvp.turn(sid, "Предложи подходящий мониторинг")
    assert rejected["kind"] == "error" and "Активация" in rejected["message"]
    assert not any(m["active"] for m in mvp.monitoring.definitions())
    assert mvp.session(sid)["plan"] == accepted
    assert not mvp.monitoring.alerts()
    activated = execute(
        mvp, sid, {"kind": "monitor_rule", "action": "activate", "monitor_id": draft["monitor_id"]}
    )
    assert activated["data"]["status"] == "ACTIVE"

def test_equivalent_discovery_conditions_keep_each_save_target(mvp):
    from fastapi.testclient import TestClient
    from portfolio.web import create_app

    with TestClient(create_app(mvp)) as client:
        sid = client.post("/api/sessions").json()["id"]
        def action(request):
            response = client.post("/api/actions", json={"session_id": sid, "request": request})
            assert response.status_code == 200, response.text
            return response.json()["data"]

        data = action({"kind": "discover_segments", "features": ["channel", "score", "new_repeat"]})
        first = data["rows"][0]
        assert first["sample_n"] == 1600
        assert first["alternatives"]
        alternative = first["alternatives"][0]
        assert alternative["predicate"] != first["predicate"]
        saved = action({"kind": "segment", "action": "save", "analysis_id": data["analysis_id"],
                        "name": "Альтернативное условие", "alternative": 1})
        assert saved["expression"] == alternative["predicate"]
        assert data["overlap"]["union_sample_n"] <= sum(row["sample_n"] for row in data["rows"][:5])

def test_partner_mix_component_opens_exact_subgroup(mvp):
    from fastapi.testclient import TestClient
    from portfolio.web import create_app

    with TestClient(create_app(mvp)) as client:
        sid = client.post("/api/sessions").json()["id"]
        def ask(request):
            value = client.post("/api/actions", json={"session_id": sid, "request": request}).json()
            assert value["kind"] != "error", value
            return value

        data = ask({"kind": "partner_diagnostics"})["data"]
        index, partner = next(
            (i, row) for i, row in enumerate(data["rows"]) if row["partner_id"] == "P1"
        )
        component = next(i for i, row in enumerate(partner["decomposition"]["components"])
                         if row["group"] == [500, "new"])
        opened = ask({"kind": "segment", "action": "drill_down", "analysis_id": data["analysis_id"],
                      "row": index, "component": component})
        assert opened["kind"] == "analysis"
        assert {(f["field"], f["op"], f["value"]) for f in opened["plan"]["filters"]} == {
            ("partner_id", "eq", "P1"), ("new_repeat", "eq", "new"),
            ("score", "gte", 500), ("score", "lt", 550),
        }
        assert opened["analysis"]["snapshot_id"] == data["snapshot_id"]
