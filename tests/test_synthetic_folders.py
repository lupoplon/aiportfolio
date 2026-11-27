"""Uploadable CSV snapshots exercise the real preparation and analysis service."""

import csv

import pytest
from conftest import ScriptedProvider
from fastapi.testclient import TestClient

from portfolio.config import Catalog
from portfolio.contracts import Condition, Plan
from portfolio.customer_demo import COLUMNS, DEMO_RUB_PER_BYN
from portfolio.data import Repository
from portfolio.service import Application
from portfolio.synthetic import DATES, write_demo
from portfolio.web import create_app


@pytest.fixture(scope="module")
def folders(tmp_path_factory):
    root = tmp_path_factory.mktemp("snapshots")
    write_demo(root)
    return root


def test_native_snapshot_folders_have_three_parts_and_no_archives(folders):
    assert not list(folders.rglob("*.zip"))
    common = {}
    for at in DATES:
        folder = folders / at
        assert {p.name for p in folder.glob("*.csv")} == {
            "applications.csv",
            "monthly.csv",
            "overdue.csv",
        }
        with (folder / "applications.csv").open() as stream:
            reader = csv.DictReader(stream)
            assert {"decision", "loan_id", "score", "bki__score"} <= set(reader.fieldnames)
            assert len(COLUMNS) == len(set(COLUMNS)) == 54
            assert set(COLUMNS) <= set(reader.fieldnames)
            applications = list(reader)
        loans = [row for row in applications if row["decision"] == "2"]
        assert all(not row["loan_id"] for row in applications if row["decision"] != "2")
        assert {r["product"] for r in loans} == {"cash"}
        assert min(r["origination_date"] for r in loans) == "2024-07-01"
        if at == DATES[0]:
            assert len({r["origination_date"][:7] for r in loans}) == 24
        assert all(r["origination_date"] <= at for r in loans)
        assert len({row["Сумма выдачи SUM"] for row in loans}) >= 6
        assert {row["Продуктовая группа"] for row in loans} == {"Потреб"}
        assert all(not row["Номер заявки"] for row in applications if row["decision"] != "2")
        for row in loans[::113]:
            assert row["Дата договора"] == row["origination_date"]
            assert row["Номер заявкиКод субпродукта"] == (
                row["Номер заявки"] + "-" + row["Код субпродукта"]
            )
            assert float(row["Сумма выдачи SUM"]) == pytest.approx(
                float(row["original_principal_amount"]) / DEMO_RUB_PER_BYN, abs=0.005
            )
            if row["partner_id"] == "P_SCORE":
                assert float(row["модельный pd"]) <= 0.018
                assert row["Кредитный рейтинг"] in {"A", "B"}
            if row["origination_date"] > "2026-06-30":
                assert row["Остаток на 01.07.26"] == row["Длит-ть на 01.07.26"] == ""
            else:
                payload = tuple(row[column] for column in COLUMNS)
                assert common.setdefault(row["loan_id"], payload) == payload


def test_csv_folder_uploads_publish_and_render_both_analyses(folders, tmp_path, monkeypatch):
    monkeypatch.setenv("EDA_MVP_ENABLED", "1")
    app = Application(Repository(tmp_path / "folders.sqlite", Catalog()), ScriptedProvider())
    baseline = None
    try:
        with TestClient(create_app(app)) as client:
            for index, at in enumerate(DATES):
                batch = client.post("/api/preparation/batches", json={"name": at}).json()
                for kind in ("applications", "monthly", "overdue"):
                    response = client.put(
                        f"/api/preparation/batches/{batch['id']}/sources/{kind}",
                        content=(folders / at / (kind + ".csv")).read_bytes(),
                    )
                    assert response.status_code == 200, response.text
                built = client.post(f"/api/preparation/batches/{batch['id']}/build")
                assert built.status_code == 200, built.text
                built = built.json()
                assert built["report"]["coverage"] == at
                assert set(COLUMNS) <= set(built["report"]["unregistered_features"])
                published = client.post(f"/api/preparation/builds/{built['id']}/publish")
                assert published.status_code == 200, published.text
                assert published.json()["coverage"] == at
                if index == 0:
                    discovery = app.analysis_tools.run(
                        {
                            "plan": Plan(metrics=["npl30_4mob"], mature_only=True).model_dump(),
                            "operation": {
                                "kind": "discover_segments",
                                "features": ["partner_id", "score"],
                            },
                        }
                    )["data"]
                    found = {
                        f["value"]
                        for row in discovery["rows"][:10]
                        for f in row["predicate"]
                        if f["field"] == "partner_id" and f["op"] == "eq"
                    }
                    assert {"P_SCORE", "P_RARE"} <= found
                    assert "P_TINY" not in found
                sid = app.new_session()["id"]
                calendar = app.analyze(
                    sid,
                    Plan(
                        view="calendar",
                        metrics=["dpd30_balance_rate"],
                        period_from="2026-06-01",
                        filters=[
                            Condition(field="partner_id", op="eq", value="P1"),
                            Condition(field="score", op="lt", value=550),
                            Condition(field="origination_date", op="lte", value="2026-02-28"),
                        ],
                    ),
                )["analysis"]
                assert calendar["rows"][-1]["dpd30_balance_rate"] == pytest.approx(
                    [0.06, 0.12, 0.16, 0.04][index]
                )
                vintage = app.analyze(
                    sid,
                    Plan(
                        metrics=["npl30_4mob"],
                        mature_only=True,
                        filters=[Condition(field="partner_id", op="eq", value="P_SCORE")],
                    ),
                )["analysis"]
                assert vintage["rows"] and all(
                    r["_evidence"]["npl30_4mob"]["status"] == "AVAILABLE" for r in vintage["rows"]
                )
                assert vintage["rows"][0]["npl30_4mob"] == pytest.approx(0.18)
                if baseline is None:
                    baseline = calendar
                    app.analyze(sid, Plan.model_validate(calendar["provenance"]["plan"]))
                    app.turn(
                        sid,
                        "save",
                        proposal={"kind": "monitor", "action": "save", "name": "CSV updates"},
                    )
                    assert app.monitors()[0]["comparison"]["rows"] == []
                else:
                    comparison = app.monitors()[0]["comparison"]
                    assert comparison["status"] == "NEW_PERIOD"
                    assert comparison["rows"][0]["before_period"] == "2026-06-01"
                    assert comparison["rows"][0]["after_period"] == at[:7] + "-01"
                    assert comparison["rows"][0]["segment"] == "CSV updates"
                    assert comparison["rows"][0]["before"] == pytest.approx(.06)
                    assert comparison["rows"][0]["after"] == pytest.approx(
                        [0.06, 0.12, 0.16, 0.04][index]
                    )
                assert app.archive.artifact(baseline["analysis_id"]) == baseline
            assert app.provider.payloads == []
    finally:
        app.checkpoint_conn.close()
        app.repo.db.close()
