"""Forecast and visual research acceptance through public analytical HTTP routes."""

import calendar
import io
import json
import zipfile
from datetime import date

import pytest
from fastapi.testclient import TestClient

from portfolio.data import add_month, mob
from portfolio.vintage_forecast import ACTUAL, FORECAST, train
from portfolio.web import create_app
from test_preparation import csv_bytes


def portfolio(coverage, *, product="cash", count=120, vintages=None, unique_regions=False):
    applications, loans, months = [], [], []
    for vintage in vintages or ("2026-01-01", "2026-02-01", "2026-03-01", "2026-04-01", "2026-07-01"):
        for n in range(count):
            identifier = f"{vintage}-{n}"
            group = "partner" if n < 30 else "direct"
            applications.append(dict(application_id=identifier, customer_id=identifier,
                                     application_date=vintage, decision=2, product=product))
            loans.append(dict(loan_id=identifier, application_id=identifier, customer_id=identifier,
                              origination_date=vintage, original_principal_amount=10000,
                              interest_rate=.2, original_term_months=12, product=product, partner_id="P10",
                              channel=group, region=str(n) if unique_regions else ("Север" if n % 2 else "Юг"),
                              score=550 if n < 30 else 700))
            bad = n < 24 or 30 <= n < 36
            for age in range(mob(vintage, coverage) + 1):
                at = date.fromisoformat(add_month(vintage, age))
                end = at.replace(day=calendar.monthrange(at.year, at.month)[1])
                days = 6 if age == 1 and n < 30 else 35 if age >= 4 and bad else 0
                months.append(dict(loan_id=identifier, customer_id=identifier, snapshot_date=end,
                                   principal_balance=8000, days_past_due=days, status="active"))
    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for kind, rows in (("applications", applications), ("loans", loans), ("monthly", months)):
            zip_file.writestr(kind + ".csv", csv_bytes(rows))
    return bundle.getvalue()


def run(client, plan, operation):
    response = client.post("/api/analysis-tools/run", json={"plan": plan, "operation": operation})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_forecast_signal_and_mature_actual(app, monkeypatch, tmp_path):
    snapshot = app.upload(portfolio("2026-08-31"), replace=True)["snapshot_id"]
    plan = {"view": "vintage", "metrics": [ACTUAL, FORECAST],
            "period_from": "2026-07-01", "period_to": "2026-07-01"}
    with TestClient(create_app(app)) as client:
        result = run(client, plan, {"kind": "analysis"})
        assert result["rows"][0]["_evidence"][FORECAST]["status"] == "FORECAST_MODEL_UNAVAILABLE"
        path = tmp_path / "model.json"
        model = train(app.archive.engine(snapshot), snapshot)
        assert model["train_through"] == "2026-01-01"
        path.write_text(json.dumps(model))
        monkeypatch.setenv("PORTFOLIO_FORECAST_MODEL", str(path))

        expected = (30 * 25 / 32 + 90 * 7 / 92) / 120
        forecast = run(client, plan, {"kind": "analysis"})
        row = forecast["rows"][0]
        assert row[ACTUAL] is None
        assert row[FORECAST] == pytest.approx(expected)
        assert row["_evidence"][FORECAST]["model_version"] == model["version"]

        request = {"kind": "forecast_signals", "threshold": .20, "min_n": 100}
        signals = run(client, plan, request)
        signal = signals["rows"][0]
        assert signal["status"] == "BREACHED"
        assert run(client, plan, request)["analysis_id"] == signals["analysis_id"]
        run(client, plan | {"metrics": [FORECAST, ACTUAL]}, request)
        assert len(client.get("/api/forecasts").json()) == 1
        assert run(client, signal["open_plan"], {"kind": "analysis"})["rows"][0][FORECAST] == pytest.approx(expected)

        compare = {"kind": "forecast_compare", "analysis_id": signals["analysis_id"], "row": 0}
        assert run(client, plan, compare)["rows"][0]["status"] == "ACTUAL_IMMATURE"
        app.upload(portfolio("2026-11-30"), replace=True)
        actual = run(client, plan, compare)["rows"][0]
        assert actual["actual"] == .25
        assert actual["difference"] == pytest.approx(.25 - expected)
        assert client.get("/api/artifacts/" + signals["analysis_id"]).json() == signals


def test_tree_leaf_reconciles_with_analysis_and_pair_reference(app):
    app.upload(portfolio("2026-08-31"), replace=True)
    plan = {"view": "vintage", "metrics": [ACTUAL], "mature_only": True,
            "period_from": "2026-01-01", "period_to": "2026-04-01"}
    with TestClient(create_app(app)) as client:
        tree = run(client, plan, {"kind": "risk_tree", "depth": 2, "min_leaf": 50})["tree"]
        assert tree["sample"] == 480
        assert tree["value"] == .25
        assert len(tree["children"]) == 2
        assert tree["children"][1]["composition"]["values"] == ["partner"]
        for branch in tree["children"]:
            metric = run(client, plan | {"view": "segments", "filters": branch["conditions"]},
                         {"kind": "analysis"})["rows"][0]
            assert metric[ACTUAL] == branch["value"]
            assert metric["_evidence"][ACTUAL]["sample"] == branch["sample"]
        pairs = run(client, plan | {"groups": [{"field": "channel"}, {"field": "score"}]},
                    {"kind": "group_table"})
        assert pairs["reference"]["value"] == .25


def test_small_pos_partner_is_available_as_an_ordinary_segment(app):
    app.upload(portfolio("2026-08-31", product="POS", count=10), replace=True)
    plan = {"view": "vintage", "metrics": [ACTUAL], "mature_only": True,
            "period_from": "2026-01-01", "period_to": "2026-01-01",
            "filters": [{"field": "product", "op": "eq", "value": "POS"}],
            "groups": [{"field": "partner_id"}]}
    with TestClient(create_app(app)) as client:
        rows = run(client, plan, {"kind": "group_table"})["rows"]
        assert len(rows) == 1
        assert rows[0]["partner_id"] == "P10"
        assert rows[0]["_evidence"][ACTUAL]["sample"] == 10
        assert rows[0][ACTUAL] == 1


def test_attribute_cards_include_more_than_four_features_and_hover_details(app):
    app.upload(portfolio("2026-08-31"), replace=True)
    fields = ["channel", "score", "partner_id", "product", "region"]
    plan = {"view": "vintage", "metrics": [ACTUAL], "mature_only": True,
            "period_from": "2026-01-01", "period_to": "2026-04-01"}
    with TestClient(create_app(app)) as client:
        cards = run(client, plan, {"kind": "attribute_cards",
                                  "features": [{"field": field} for field in fields]})["cards"]
        assert [card["field"] for card in cards] == fields
        partner = next(row for row in cards[0]["data"]["rows"] if row["channel"] == "partner")
        assert partner["_research"] == {"issued": 1200000, "bad_count": 96}
        assert len(partner["_evidence"][ACTUAL]["interval"]) == 2
        assert "woe" in partner["_evidence"][ACTUAL]
        ranking = run(client, plan, {"kind": "pair_rank",
                                    "features": [{"field": field} for field in fields]})["rows"]
        assert ranking and ranking[0]["excess_count"] > 0
        assert ranking[0]["worst_values"]
        assert ranking[0]["reference"] == .25
        assert ranking[0]["numerator"] == 96
        assert ranking[0]["excess_count"] == pytest.approx(66)

def test_forecast_reports_multiple_held_out_vintages_and_small_segments(app):
    vintages = [f"2025-{month:02d}-01" for month in range(1, 13)]
    snapshot = app.upload(portfolio("2026-04-30", vintages=vintages), replace=True)["snapshot_id"]
    model = train(app.archive.engine(snapshot), snapshot)
    report = model["validation_report"]
    assert report["status"] == "AVAILABLE"
    assert add_month(model["train_through"], 4) <= report["fit_as_of"]
    totals = [row for row in report["rows"] if row["field"] == "vintage"]
    assert [row["vintage"] for row in totals] == vintages[-3:]
    for row in totals:
        assert row["coverage"] == 1 and row["sample"] == 120
        assert row["actual"] == .25
        assert row["error"] == pytest.approx(.25 - row["forecast"])
    assert all(row["status"] == "INSUFFICIENT_DATA" and row["sample"] == 30
               for row in report["rows"] if row["group"] == "partner")

def test_attribute_pages_keep_all_groups_over_the_normal_result_limit(app):
    app.repo.catalog.data["limits"]["max_rows"] = 10
    app.upload(portfolio("2026-08-31", unique_regions=True), replace=True)
    plan = {"view": "vintage", "metrics": [ACTUAL], "mature_only": True,
            "period_from": "2026-01-01", "period_to": "2026-01-01"}
    with TestClient(create_app(app)) as client:
        group = {"field": "region"}
        ordinary = client.post("/api/analysis-tools/run", json={
            "plan": plan | {"groups": [group]}, "operation": {"kind": "group_table"},
        })
        assert ordinary.status_code == 400
        shown = []
        for offset in (0, 50, 100):
            data = run(client, plan, {"kind": "attribute_cards", "features": [group],
                                      "offset": offset, "page_size": 50})["cards"][0]["data"]
            assert data["total_groups"] == 120
            assert data["reference"]["value"] == .25
            shown.extend(row["region"] for row in data["rows"])
        assert len(shown) == len(set(shown)) == 120
