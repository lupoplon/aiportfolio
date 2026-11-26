"""Group tables and drill-down through the public analysis HTTP boundary."""

from fastapi.testclient import TestClient

from portfolio.web import create_app
from test_preparation_v2 import publish_sources
from test_unified_applications import unified_sources


def test_pair_preserves_boundary_and_missing_group_when_applied(app):
    sources = unified_sources()
    entries = sources["applications"].decode().splitlines()
    sources["applications"] = (
        "\n".join(
            line + value
            for line, value in zip(
                entries, (",channel,score", ",Online,500", ",,600", ",Online,", ",Online,")
            )
        )
        + "\n"
    ).encode()
    with TestClient(create_app(app)) as client:
        snapshot = publish_sources(client, sources)["snapshot_id"]
        base = {
            "view": "vintage",
            "snapshot_id": snapshot,
            "metrics": ["issued_amount"],
            "period_from": "2026-01-01",
            "period_to": "2026-01-01",
            "filters": [{"field": "product", "op": "eq", "value": "POS"}],
            "groups": [
                {
                    "field": "score",
                    "kind": "bands",
                    "bands": [
                        {"label": "Ниже 600", "upper": 600},
                        {"label": "От 600", "lower": 600, "upper": 650},
                    ],
                },
                {"field": "channel"},
            ],
        }
        url = "/api/analysis-tools/run"
        response = client.post(url, json={"plan": base, "operation": {"kind": "group_table"}})
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert {(r["score"], r["issued_amount"]) for r in data["rows"]} == {
            ("Ниже 600", 1000),
            ("От 600", 2000),
        }
        row = next(r for r in data["rows"] if r["score"] == "От 600")
        assert row["_evidence"]["issued_amount"]["sample"] == 1
        assert row["_conditions"] == [
            {"field": "score", "op": "gte", "value": 600},
            {"field": "score", "op": "lt", "value": 650},
            {"field": "channel", "op": "is_null", "value": None},
        ]
        plan = base | {"groups": [], "filters": base["filters"] + row["_conditions"]}
        result = client.post(url, json={"plan": plan, "operation": {"kind": "analysis"}})
        assert result.status_code == 200, result.text
        assert [r["issued_amount"] for r in result.json()["data"]["rows"]] == [2000]


def test_attributes_use_one_metric_and_show_immaturity(app):
    with TestClient(create_app(app)) as client:
        snapshot = publish_sources(client, unified_sources())["snapshot_id"]
        result = client.post(
            "/api/analysis-tools/run",
            json={
                "plan": {
                    "view": "vintage",
                    "snapshot_id": snapshot,
                    "metrics": ["npl30_4mob"],
                    "groups": [{"field": "product"}],
                    "mature_only": True,
                },
                "operation": {"kind": "group_table"},
            },
        )
        assert result.status_code == 200, result.text
        assert result.json()["data"]["rows"] == []


def test_pair_applies_decimal_and_residual_bands(app):
    sources = unified_sources()
    entries = sources["applications"].decode().replace(",1000,0.2,", ",0.30,0.2,").splitlines()
    sources["applications"] = (
        "\n".join(
            line + value
            for line, value in zip(
                entries, (",channel", ",Online", ",Не заполнено", ",Online", ",")
            )
        )
        + "\n"
    ).encode()
    sources["monthly"] = sources["monthly"].replace(b",900,active,", b",0.20,active,")
    with TestClient(create_app(app)) as client:
        snapshot = publish_sources(client, sources)["snapshot_id"]
        base = {
            "view": "vintage",
            "snapshot_id": snapshot,
            "metrics": ["issued_amount"],
            "groups": [
                {"field": "original_principal_amount", "kind": "bucket", "width": 0.05},
                {
                    "field": "origination_date",
                    "kind": "bands",
                    "bands": [
                        {"label": "Другой период", "lower": "2026-02-01", "upper": "2026-03-01"},
                    ],
                },
            ],
        }
        url = "/api/analysis-tools/run"
        first = client.post(url, json={"plan": base, "operation": {"kind": "group_table"}})
        assert first.status_code == 200, first.text
        rows = first.json()["data"]["rows"]
        assert len(rows) == 2
        assert any(row["original_principal_amount"] == "[0.3, 0.35)" for row in rows)
        for row in rows:
            conditions = row["_conditions"]
            assert any(condition["op"] == "outside_bands" for condition in conditions)
            response = client.post(
                url,
                json={
                    "plan": base | {"groups": [], "filters": conditions},
                    "operation": {"kind": "analysis"},
                },
            )
            assert response.status_code == 200, response.text
            assert response.json()["data"]["rows"][0]["issued_amount"] == row["issued_amount"]

        invalid = client.post(
            url,
            json={
                "plan": base
                | {
                    "filters": [
                        {
                            "field": "score",
                            "op": "outside_bands",
                            "value": ["2026-02-01", "2026-03-01"],
                        }
                    ]
                },
                "operation": {"kind": "group_table"},
            },
        )
        assert invalid.status_code == 400, invalid.text


def test_calendar_group_table_names_last_selected_month(app):
    sources = unified_sources()
    sources["monthly"] += b"L1,2026-02-28,800,active,90\nL2,2026-02-28,1600,active,0\n"
    with TestClient(create_app(app)) as client:
        snapshot = publish_sources(client, sources)["snapshot_id"]
        base = {
            "view": "calendar",
            "snapshot_id": snapshot,
            "metrics": ["portfolio_principal_balance"],
            "period_from": "2026-01-01",
            "groups": [{"field": "product"}],
        }
        url = "/api/analysis-tools/run"
        for end, expected in (("2026-01-01", 2700), ("2026-02-01", 2400)):
            response = client.post(
                url,
                json={
                    "plan": base | {"period_to": end},
                    "operation": {"kind": "group_table"},
                },
            )
            assert response.status_code == 200, response.text
            rows = response.json()["data"]["rows"]
            assert [(row["period"], row["portfolio_principal_balance"]) for row in rows] == [
                (end, expected)
            ]
