"""Definition lifecycle through HTTP and the shared application service."""

from fastapi.testclient import TestClient

from portfolio.web import create_app
from test_preparation_v2 import source_fixture, rows, publish_sources
from portfolio.preparation import encode_csv


def test_metric_draft_preview_publish_is_explicit_and_preserves_old_results(app):
    sources = source_fixture()
    observations = [dict(r, days_past_due="90" if r["loan_id"] == "L1" else "0") for r in rows(sources["monthly"])]
    sources["monthly"] = encode_csv(observations, list(observations[0]))
    with TestClient(create_app(app)) as client:
        snapshot = publish_sources(client, sources)["snapshot_id"]
        sid = client.post("/api/sessions").json()["id"]
        before = client.post("/api/analyze", json={"session_id": sid, "plan": {
            "view": "calendar", "metrics": ["dpd30_balance_rate"], "snapshot_id": snapshot,
        }}).json()["analysis"]
        draft = client.post("/api/definitions/drafts", json={
            "name": "risk60", "kind": "metric", "title": "DPD60 · доля суммы",
            "template_id": "dpd30_balance_rate", "threshold": 60,
        })
        assert draft.status_code == 200, draft.text
        draft = draft.json()
        assert "risk60__v1" not in client.get("/api/catalog").json()["metrics"]
        blocked = client.post(f"/api/definitions/drafts/{draft['id']}/publish", json={"preview_id": "missing"})
        assert blocked.status_code == 400
        preview = client.post(f"/api/definitions/drafts/{draft['id']}/preview", json={
            "snapshot_id": snapshot, "plan": {"view": "calendar", "metrics": ["issued_amount"]},
        })
        assert preview.status_code == 200, preview.text
        preview = preview.json()
        assert preview["data"]["rows"][0]["risk60__v1"] == 1 / 3
        published = client.post(f"/api/definitions/drafts/{draft['id']}/publish", json={"preview_id": preview["id"]})
        assert published.status_code == 200, published.text
        published = published.json()
        assert published["version"] == 1
        assert client.get(f"/api/sessions/{sid}").json()["snapshot_id"] == snapshot
        assert client.get(f"/api/artifacts/{before['analysis_id']}").json() == before
        result = client.post("/api/analyze", json={"session_id": sid, "plan": {
            "view": "calendar", "metrics": [published["metric_id"]], "snapshot_id": published["snapshot_id"],
        }})
        assert result.status_code == 200, result.text
        assert result.json()["analysis"]["rows"][0][published["metric_id"]] == 1 / 3


def test_published_versions_survive_restart_and_changes_create_explicit_new_metric(app):
    from portfolio.data import Repository
    from portfolio.config import Catalog
    from portfolio.service import Application
    from portfolio.contracts import Plan

    first = app.definitions.create({"kind": "metric", "name": "risk_custom", "title": "Risk",
                                    "template_id": "dpd30_balance_rate", "threshold": 30})
    preview = app.definitions.preview(first["id"], {"plan": {"view": "calendar", "metrics": []}})
    v1 = app.definitions.publish(first["id"], {"preview_id": preview["id"]})
    sid = app.new_session()["id"]
    original = app.analyze(sid, Plan(view="calendar", metrics=[v1["metric_id"]], snapshot_id=v1["snapshot_id"]))["analysis"]
    second = app.definitions.create({"kind": "metric", "name": "risk_custom", "title": "Risk",
                                     "template_id": "dpd30_balance_rate", "threshold": 90})
    preview2 = app.definitions.preview(second["id"], {"plan": {"view": "calendar", "metrics": []}})
    v2 = app.definitions.publish(second["id"], {"preview_id": preview2["id"]})
    assert v2["version"] == 2
    assert v1["metric_id"] != v2["metric_id"]
    assert app.archive.artifact(original["analysis_id"]) == original
    restored = Application(Repository(app.repo.path, Catalog()), app.provider)
    try:
        assert len(restored.definitions.catalog()["versions"]) == 2
        assert restored.repo.catalog.metrics[v1["metric_id"]]["threshold"] == 30
        assert restored.repo.catalog.metrics[v2["metric_id"]]["threshold"] == 90
        assert restored.session(sid)["snapshot_id"] == v1["snapshot_id"]
    finally:
        restored.checkpoint_conn.close()
        restored.repo.db.close()


def test_partition_definition_preview_uses_exact_date_boundaries_and_can_be_applied(app):
    sources = source_fixture()
    loans = rows(sources["loans"])
    loans[1]["origination_date"] = "2026-01-02"
    sources["loans"] = encode_csv(loans, list(loans[0]))
    with TestClient(create_app(app)) as client:
        publish_sources(client, sources)
        draft = client.post("/api/definitions/drafts", json={
            "kind": "partition", "name": "booking_periods", "title": "Периоды выдач",
            "group": {"field": "origination_date", "kind": "bands", "bands": [
                {"label": "Первый день", "lower": "2026-01-01", "upper": "2026-01-02"},
                {"label": "Со второго", "lower": "2026-01-02", "upper": "2027-01-01"},
            ]},
        })
        assert draft.status_code == 200, draft.text
        draft = draft.json()
        plan = {"view": "segments", "metrics": ["issued_loan_count"]}
        preview = client.post(f"/api/definitions/drafts/{draft['id']}/preview", json={"plan": plan})
        assert preview.status_code == 200, preview.text
        assert preview.json()["plan"]["groups"][0]["bands"][0]["upper"] == "2026-01-02"
        publication = client.post(f"/api/definitions/drafts/{draft['id']}/publish", json={"preview_id": preview.json()["id"]})
        assert publication.status_code == 200, publication.text
        sid = client.post("/api/sessions").json()["id"]
        applied = client.post(f"/api/definitions/versions/{publication.json()['id']}/apply", json={"session_id": sid, "plan": plan})
        assert applied.status_code == 200, applied.text
        for result in (applied.json()["analysis"], preview.json()["data"]):
            assert {r["origination_date"]: r["issued_loan_count"] for r in result["rows"]} == {"Первый день": 1, "Со второго": 1}


def test_saved_analytic_uses_shared_rule_engine_and_never_activates_monitor(app):
    sources = source_fixture()
    observations = [dict(r, days_past_due="90" if r["loan_id"] == "L1" else "0") for r in rows(sources["monthly"])]
    sources["monthly"] = encode_csv(observations, list(observations[0]))
    with TestClient(create_app(app)) as client:
        snapshot = publish_sources(client, sources)["snapshot_id"]
        plan = {"view": "calendar", "metrics": ["dpd30_balance_rate"]}
        draft = client.post("/api/definitions/drafts", json={
            "kind": "analytic", "name": "risk_level", "title": "Просрочка выше 20%",
            "call": {"plan": plan, "operation": {"kind": "anomaly", "rule": {
                "metric": "dpd30_balance_rate", "op": "gt", "threshold": 0.2, "min_sample": 1}}},
        })
        assert draft.status_code == 200, draft.text
        draft = draft.json()
        preview = client.post(f"/api/definitions/drafts/{draft['id']}/preview", json={"plan": plan})
        assert preview.status_code == 200, preview.text
        assert preview.json()["data"]["rows"][0]["flag"] is True
        published = client.post(f"/api/definitions/drafts/{draft['id']}/publish", json={"preview_id": preview.json()["id"]})
        assert published.status_code == 200, published.text
        sid = client.post("/api/sessions").json()["id"]
        result = client.post(f"/api/definitions/versions/{published.json()['id']}/apply", json={"session_id": sid, "plan": plan})
        assert result.status_code == 200, result.text
        direct = client.post("/api/analysis-tools/run", json={"plan": plan, "snapshot_id": snapshot, "operation": draft["call"]["operation"]})
        assert result.json()["data"]["analysis_id"] == direct.json()["data"]["analysis_id"]
        assert client.get("/api/pinned-monitors").json() == []


def test_segment_definition_keeps_exact_predicate(app):
    sources = source_fixture()
    with TestClient(create_app(app)) as client:
        publish_sources(client, sources)
        draft = client.post("/api/definitions/drafts", json={
            "kind": "segment", "name": "large_loans", "title": "Выдачи от 2000",
            "predicate": [{"field": "original_principal_amount", "op": "gte", "value": 2000}],
        })
        assert draft.status_code == 200, draft.text
        draft = draft.json()
        plan = {"view": "segments", "metrics": ["issued_loan_count"]}
        preview = client.post(f"/api/definitions/drafts/{draft['id']}/preview", json={"plan": plan})
        assert preview.status_code == 200, preview.text
        assert preview.json()["data"]["rows"][0]["issued_loan_count"] == 1
        published = client.post(f"/api/definitions/drafts/{draft['id']}/publish", json={"preview_id": preview.json()["id"]})
        sid = client.post("/api/sessions").json()["id"]
        result = client.post(f"/api/definitions/versions/{published.json()['id']}/apply", json={"session_id": sid, "plan": plan})
        assert result.status_code == 200, result.text
        assert result.json()["plan"]["filters"] == draft["predicate"]
        assert result.json()["analysis"]["rows"][0]["issued_loan_count"] == 1


def test_definition_publication_keeps_monitor_pin_and_does_not_emit_data_update(app):
    from portfolio.contracts import Plan
    from portfolio.mvp_contracts import MonitorRuleRequest

    monitor = app.monitoring.draft(Plan(view="segments", metrics=["npl30_4mob"]),
        MonitorRuleRequest(kind="monitor_rule", action="draft", min_n=1))
    app.monitoring.activate(monitor["monitor_id"])
    before = app.monitoring.evaluations()
    pinned = app.monitoring.definitions()
    draft = app.definitions.create({"kind": "metric", "name": "risk90", "title": "Risk90",
                                   "template_id": "dpd30_balance_rate", "threshold": 90})
    preview = app.definitions.preview(draft["id"], {"plan": {"view": "calendar"}})
    app.definitions.publish(draft["id"], {"preview_id": preview["id"]})
    app.monitoring.drain()
    assert app.monitoring.definitions() == pinned
    assert app.monitoring.evaluations() == before


def test_preview_cannot_publish_another_draft_or_stale_snapshot(app):
    import pytest
    from portfolio.demo import bundles

    payload = {"kind": "metric", "name": "risk_test", "title": "Risk",
               "template_id": "dpd30_balance_rate", "threshold": 60}
    first = app.definitions.create(payload)
    preview = app.definitions.preview(first["id"], {"plan": {"view": "calendar"}})
    second = app.definitions.create(payload | {"name": "other"})
    with pytest.raises(ValueError, match="другому черновику"):
        app.definitions.publish(second["id"], {"preview_id": preview["id"]})
    app.upload(bundles(app.repo.catalog, count=120)["2026-06-01"])
    with pytest.raises(ValueError, match="изменились"):
        app.definitions.publish(first["id"], {"preview_id": preview["id"]})
    assert "risk_test__v1" not in app.repo.catalog.metrics


def test_unsafe_formulas_and_invalid_parameters_are_rejected_before_preview(app):
    with TestClient(create_app(app)) as client:
        for extra in ({"formula": "__import__('os')"}, {"threshold": -1}, {"horizon": 999}):
            response = client.post("/api/definitions/drafts", json={"kind": "metric", "name": "unsafe", "title": "Unsafe", "template_id": "dpd30_balance_rate", **extra})
            assert response.status_code == 422
        response = client.post("/api/definitions/drafts", json={"kind": "metric", "name": "no_threshold", "title": "Bad", "template_id": "issued_amount", "threshold": 30})
        assert response.status_code == 400


def test_saved_analytic_selects_its_metric_while_preserving_working_filters(app):
    from portfolio.contracts import Plan, Condition

    draft = app.definitions.create({"kind": "analytic", "name": "fixed_risk", "title": "Risk",
        "call": {"plan": {"view": "calendar", "metrics": ["dpd30_balance_rate"]},
                 "operation": {"kind": "anomaly", "rule": {"metric": "dpd30_balance_rate", "op": "gt", "threshold": 0.1}}}})
    preview = app.definitions.preview(draft["id"], {"plan": {"view": "calendar", "metrics": ["dpd30_balance_rate"]}})
    version = app.definitions.publish(draft["id"], {"preview_id": preview["id"]})
    sid = app.new_session()["id"]
    result = app.definitions.apply(version["id"], {"session_id": sid, "plan": Plan(
        view="segments", metrics=["issued_amount"], filters=[Condition(field="product",op="eq",value="POS")]).model_dump()})
    assert result["plan"]["metrics"] == ["dpd30_balance_rate"]
    assert result["plan"]["view"] == "calendar"
    assert result["plan"]["filters"] == [{"field": "product", "op": "eq", "value": "POS"}]


def test_analytic_apply_rejects_stale_revision_and_never_changes_accepted_plan(app):
    import pytest
    from portfolio.contracts import Plan

    draft = app.definitions.create({"kind": "analytic", "name": "stale_rule", "title": "Risk",
        "call": {"plan": {"view": "calendar", "metrics": ["dpd30_balance_rate"]},
                 "operation": {"kind": "anomaly", "rule": {"metric": "dpd30_balance_rate", "op": "gt", "threshold": 0.1}}}})
    preview = app.definitions.preview(draft["id"], {"plan": {"view": "calendar", "metrics": ["dpd30_balance_rate"]}})
    version = app.definitions.publish(draft["id"], {"preview_id": preview["id"]})
    sid = app.new_session()["id"]
    app.analyze(sid, Plan(view="segments", metrics=["issued_amount"]))
    before = app.session(sid)
    with pytest.raises(ValueError, match="уже изменился"):
        app.definitions.apply(version["id"], {"session_id": sid, "revision": 0, "plan": before["plan"]})
    assert app.session(sid) == before


def test_mixed_interval_boundary_types_return_validation_error(app):
    with TestClient(create_app(app)) as client:
        response = client.post("/api/definitions/drafts", json={
            "kind": "partition", "name": "bad_bands", "title": "Bad bands",
            "group": {"field": "score", "kind": "bands", "bands": [
                {"label": "Bad", "lower": 0, "upper": "2026-01-01"}]},
        })
        assert response.status_code == 422


def test_sibling_drafts_cannot_publish_different_partitions_as_same_version(app):
    import pytest

    payload = {"kind": "partition", "name": "parallel_scores", "title": "Score",
               "group": {"field": "score", "kind": "bucket", "width": 50}}
    first = app.definitions.create(payload)
    second = app.definitions.create(payload | {"group": {"field": "score", "kind": "bucket", "width": 100}})
    plan = {"view": "segments", "metrics": ["issued_amount"]}
    preview = app.definitions.preview(first["id"], {"plan": plan})
    published = app.definitions.publish(first["id"], {"preview_id": preview["id"]})
    preview2 = app.definitions.preview(second["id"], {"plan": plan})
    with pytest.raises(ValueError, match="Версия уже опубликована"):
        app.definitions.publish(second["id"], {"preview_id": preview2["id"]})
    assert app.definitions.catalog()["versions"] == [published]
    replacement = app.definitions.create(payload | {"group": {"field": "score", "kind": "bucket", "width": 100}})
    preview3 = app.definitions.preview(replacement["id"], {"plan": plan})
    next_version = app.definitions.publish(replacement["id"], {"preview_id": preview3["id"]})
    assert next_version["version"] == 2
    assert app.definitions.publish(first["id"], {"preview_id": preview["id"]}) == published


def test_analytic_preserves_explicit_saved_parameters_and_inherits_untouched_context(app):
    with TestClient(create_app(app)) as client:
        publish_sources(client, source_fixture())
    saved = {"view": "vintage", "metrics": ["issued_amount"],
             "period_from": "2026-01-01", "period_to": "2026-02-01",
             "statistics": [{"field": "original_principal_amount", "op": "sum"}],
             "contribution": True, "horizon": 6, "min_sample": 2, "mature_only": True, "top_n": 10}
    draft = app.definitions.create({"kind": "analytic", "name": "fixed_parameters", "title": "Fixed period",
        "call": {"plan": saved, "operation": {"kind": "analysis", "actions": []}}})
    working = {"view": "segments", "metrics": ["issued_loan_count"],
               "period_from": "2024-01-01", "period_to": "2026-06-01",
               "groups": [{"field": "channel", "kind": "category"}],
               "filters": [{"field": "product", "op": "eq", "value": "POS"}]}
    preview = app.definitions.preview(draft["id"], {"plan": working})
    for key, value in saved.items():
        if key == "statistics":
            assert preview["plan"][key][0]["field"] == "original_principal_amount"
            assert preview["plan"][key][0]["op"] == "sum"
        else:
            assert preview["plan"][key] == value
    assert preview["plan"]["filters"] == working["filters"]
    assert preview["plan"]["groups"][0]["field"] == "channel"
    assert {r["period"] for r in preview["data"]["rows"]} == {"2026-01-01"}
    assert preview["data"]["rows"][0]["issued_amount"] == 3000
    version = app.definitions.publish(draft["id"], {"preview_id": preview["id"]})
    sid = app.new_session()["id"]
    result = app.definitions.apply(version["id"], {"session_id": sid, "plan": working})
    assert result["plan"] | {"snapshot_id": result["data"]["snapshot_id"]} == preview["plan"]


def test_analytic_preview_rejects_missing_saved_snapshot(app):
    import pytest

    draft = app.definitions.create({"kind": "analytic", "name": "missing_snapshot", "title": "Pinned",
        "call": {"snapshot_id": "missing-pinned-snapshot",
                 "plan": {"view": "segments", "metrics": ["issued_amount"]},
                 "operation": {"kind": "analysis", "actions": []}}})
    with pytest.raises(ValueError, match="Snapshot не найден"):
        app.definitions.preview(draft["id"], {"plan": {"view": "segments", "metrics": ["issued_amount"]}})


def test_analytic_saved_snapshot_is_used_after_new_upload_and_conflicts_are_rejected(app):
    import pytest
    from portfolio.demo import bundles

    snapshot = app.archive.latest()
    plan = {"view": "segments", "metrics": ["issued_amount"]}
    draft = app.definitions.create({"kind": "analytic", "name": "pinned_snapshot", "title": "Pinned",
        "call": {"snapshot_id": snapshot, "plan": plan, "operation": {"kind": "analysis", "actions": []}}})
    preview = app.definitions.preview(draft["id"], {"plan": plan})
    version = app.definitions.publish(draft["id"], {"preview_id": preview["id"]})
    app.upload(bundles(app.repo.catalog, count=120)["2026-06-01"])
    current = app.archive.latest()
    assert current != snapshot
    with pytest.raises(ValueError, match="Противоречивые snapshot_id"):
        app.definitions.preview(draft["id"], {"plan": plan, "snapshot_id": current})
    historical = app.definitions.preview(draft["id"], {"plan": plan})
    assert historical["snapshot_id"] == snapshot
    sid = app.new_session()["id"]
    result = app.definitions.apply(version["id"], {"session_id": sid, "plan": plan})
    assert result["data"]["snapshot_id"] == snapshot
    assert result["data"]["rows"][0]["issued_amount"] == preview["data"]["rows"][0]["issued_amount"]
    with pytest.raises(ValueError, match="Противоречивые snapshot_id"):
        app.definitions.apply(version["id"], {"session_id": sid, "plan": plan | {"snapshot_id": current}})
