"""Regressions from the analyst scenario walkthrough, through public routes."""
import pytest
from fastapi.testclient import TestClient

from eda_agent.fixtures import credit_bundle
from portfolio.demo import bundles
from portfolio.web import create_app


def test_absolute_jump_defaults_to_one_transition(app):
    app.upload(credit_bundle("S1"), replace=True)
    plan = {
        "view": "vintage", "metrics": ["npl30_4mob"], "mature_only": True,
        "period_from": "2026-03-01", "period_to": "2026-04-01",
        "filters": [
            {"field": "channel", "op": "eq", "value": "partner"},
            {"field": "score", "op": "gte", "value": 500},
            {"field": "score", "op": "lt", "value": 550},
        ],
    }
    with TestClient(create_app(app)) as client:
        for threshold, steps, breached, change in [
            (.03, None, False, .028), (.02, None, True, .028), (.03, 3, True, .084),
        ]:
            rule = {"metric": "npl30_4mob", "op": "absolute_increase_gt", "threshold": threshold}
            if steps is not None:
                rule["steps"] = steps
            response = client.post("/api/analysis-tools/run", json={
                "plan": plan, "operation": {"kind": "anomaly", "rule": rule},
            })
            assert response.status_code == 200, response.text
            row = response.json()["data"]["rows"][0]
            assert row["change"] == pytest.approx(change)
            assert row["flag"] is breached
            assert len(row["window"]) == (steps or 1) + 1


def test_saved_view_comparison_names_filtered_population(app):
    with TestClient(create_app(app)) as client:
        sid = client.post("/api/sessions").json()["id"]
        plan = {
            "view": "calendar", "metrics": ["dpd30_balance_rate"],
            "filters": [{"field": "channel", "op": "eq", "value": "partner"}],
        }
        client.post("/api/analyze", json={"session_id": sid, "plan": plan}).raise_for_status()
        saved = client.post("/api/actions", json={
            "session_id": sid,
            "request": {"kind": "monitor", "action": "save", "name": "Партнёрский канал"},
        }).json()
        assert saved["kind"] == "monitor", saved
        app.upload(bundles(app.repo.catalog, count=96)["2026-08-01"])
        comparison = client.get("/api/monitors").json()[0]["comparison"]
        assert comparison["status"] == "NEW_PERIOD"
        assert comparison["rows"][0]["segment"] == "Партнёрский канал"
        assert comparison["rows"][0]["before_period"] == "2026-06-01"
        assert comparison["rows"][0]["after_period"] == "2026-08-01"

def test_quarter_approvals_include_last_june_day_and_report_missing_months(app):
    import csv
    import io
    import zipfile
    from test_preparation import csv_bytes

    source = credit_bundle("S1")
    plan = {"view": "segments", "metrics": ["approval_rate"],
            "period_from": "2026-04-01", "period_to": "2026-06-30",
            "filters": [{"field": "channel", "op": "eq", "value": "partner"}]}
    app.upload(source, replace=True)
    with TestClient(create_app(app)) as client:
        def result():
            response = client.post("/api/analysis-tools/run", json={
                "plan": plan, "operation": {"kind": "analysis"},
            })
            assert response.status_code == 200, response.text
            return response.json()["data"]

        assert result()["application_period"]["missing_months"] == ["2026-05-01", "2026-06-01"]
        changed = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(source)) as old, zipfile.ZipFile(changed, "w") as new:
            for filename in old.namelist():
                content = old.read(filename)
                if filename == "applications.csv":
                    rows = list(csv.DictReader(io.StringIO(content.decode())))
                    partner = next(row for row in rows if row["channel"] == "partner")
                    rows += [
                        dict(partner, application_id="review-may", customer_id="review-may",
                             application_date="2026-05-15", decision="0"),
                        dict(partner, application_id="review-june", customer_id="review-june",
                             application_date="2026-06-30", decision="1"),
                    ]
                    content = csv_bytes(rows)
                new.writestr(filename, content)
        app.upload(changed.getvalue(), replace=True)
        report = result()
        assert report["application_period"]["missing_months"] == []
        evidence = report["rows"][0]["_evidence"]["approval_rate"]
        assert (evidence["numerator"], evidence["denominator"]) == (956, 1052)

def test_publication_reports_monitoring_and_clears_progress_after_retry(app, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from test_unified_applications import unified_sources

    entered, release = Event(), Event()
    recalculate = app.recalculate

    def delayed():
        entered.set()
        assert release.wait(10)
        return recalculate()

    monkeypatch.setattr(app, "recalculate", delayed)
    with TestClient(create_app(app)) as client:
        batch = client.post("/api/preparation/batches", json={}).json()["id"]
        for kind, content in unified_sources().items():
            client.put(f"/api/preparation/batches/{batch}/sources/{kind}", content=content).raise_for_status()
        built = client.post(f"/api/preparation/batches/{batch}/build").json()["id"]
        endpoint = f"/api/preparation/builds/{built}"
        with ThreadPoolExecutor(max_workers=1) as worker:
            pending = worker.submit(client.post, endpoint + "/publish")
            try:
                assert entered.wait(10)
                assert client.get(endpoint + "/progress").json()["stage"] == "monitoring"
            finally:
                release.set()
            assert pending.result(timeout=10).status_code == 200
        assert client.get(endpoint + "/progress").json()["stage"] is None
        assert client.post(endpoint + "/publish").json()["already_published"] is True

def test_monitor_distinguishes_new_vintage_from_revised_history(app, monkeypatch):
    from test_forecast_and_research import portfolio

    monkeypatch.setenv("EDA_MVP_ENABLED", "1")
    app.upload(portfolio("2026-08-31"), replace=True)
    with TestClient(create_app(app)) as client:
        sid = client.post("/api/sessions").json()["id"]
        def action(request):
            return client.post("/api/actions", json={"session_id": sid, "request": request}).json()

        draft = action({"kind": "monitor_rule", "action": "draft", "min_n": 100})
        assert draft["kind"] == "monitor_rule", draft
        activated = action({"kind": "monitor_rule", "action": "activate",
                            "monitor_id": draft["data"]["monitor_id"]})
        assert activated["kind"] == "monitor_rule", activated
        app.upload(portfolio("2026-11-30"), replace=True)
        later = client.get("/api/alerts").json()["evaluations"][-1]
        assert later["change_type"] == "NEW_PERIOD"
        assert later["periods"][-1] == "2026-07-01"
        assert later["as_of"] == "2026-11-30"
