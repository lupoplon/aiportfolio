"""NPL account ratios reconcile to independent source rows, never money weights."""

import csv
import io
import zipfile

import pytest
from conftest import ScriptedProvider
from fastapi.testclient import TestClient

from portfolio.config import Catalog
from portfolio.contracts import Condition, Plan
from portfolio.data import Repository
from portfolio.periods import add_month
from portfolio.service import Application
from portfolio.web import create_app

BASES = ["npl30_2mob", "npl30_3mob", "npl30_4mob", "npl90_4mob", "npl30_6mob", "npl90_12mob"]
NEW = [mid + "_account_rate" for mid in BASES]


@pytest.fixture
def counts_app(tmp_path):
    c = Catalog()
    records = {"applications": [], "loans": [], "monthly": []}
    for origin, size, late in [
        ("2025-01-01", 5, True),
        ("2025-02-01", 2, False),
        ("2026-05-01", 5, True),
    ]:
        for j in range(size):
            lid = f"L{origin}-{j}"
            common = {"customer_id": "C" + lid, "product": "cash", "region": origin}
            records["applications"].append(
                dict(common, application_id="A" + lid, application_date=origin, decision=2)
            )
            records["loans"].append(
                dict(
                    common,
                    loan_id=lid,
                    application_id="A" + lid,
                    origination_date=origin,
                    original_principal_amount=[1000, 9000, 2000, 3000, 20000][j],
                    interest_rate=0.2,
                    original_term_months=24,
                )
            )
            age = 0
            while add_month(origin, age) <= "2026-06-01":
                at = add_month(origin, age)
                from calendar import monthrange

                end = at[:8] + str(monthrange(int(at[:4]), int(at[5:7]))[1])
                closed = late and j == 2 and age == 1
                dpd = 0
                if late and age >= 1:
                    if j == 0:
                        dpd = (
                            0
                            if age == 3
                            else 10
                            if age == 1
                            else min(180, 35 + max(0, age - 4) * 30)
                        )
                    if j == 1:
                        dpd = min(180, 10 if age == 1 else 35 + (age - 2) * 30)
                    if j == 4:
                        dpd = 10 if age == 1 else 35 if age == 2 else 0
                records["monthly"].append(
                    {
                        "loan_id": lid,
                        "snapshot_date": end,
                        "principal_balance": 0
                        if closed
                        else [1000, 9000, 2000, 3000, 20000][j] * 0.8,
                        "days_past_due": 0 if closed else dpd,
                        "status": "closed" if closed else "active",
                    }
                )
                if closed:
                    break
                age += 1
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for role, rows in records.items():
            text = io.StringIO()
            writer = csv.DictWriter(
                text, fieldnames=[v["name"] for v in c.tables[role]["fields"].values()]
            )
            writer.writeheader()
            writer.writerows(rows)
            archive.writestr(role + ".csv", text.getvalue())
    app = Application(Repository(tmp_path / "counts.sqlite", c), ScriptedProvider())
    app.upload(buffer.getvalue())
    yield app
    app.checkpoint_conn.close()
    app.repo.db.close()


def test_registered_account_ratios_are_last_and_do_not_replace_counts():
    metrics = Catalog().metrics
    assert list(metrics)[-len(NEW) :] == NEW
    for base, new in zip(BASES, NEW):
        assert metrics[new]["op"] == "account_ratio" and metrics[new]["unit"] == "ratio"
        assert metrics[new]["version"] == "1.0"
        assert metrics[new]["horizon"] == metrics[base]["horizon"]
        assert metrics[new]["threshold"] == metrics[base]["threshold"]
        assert "доля по количеству" in metrics[new]["title"]
        assert metrics[base + "_count"]["op"] == "bad_count"
        assert metrics[base + "_amount"]["op"] == "bad_amount"
        assert metrics[base]["op"] == "ratio"


def test_all_horizons_reconcile_to_source_counts(counts_app):
    app = counts_app
    data = app.engine.run(Plan(metrics=NEW, mature_only=True))
    source = app.repo.records("loans")
    observations = app.repo.records("monthly")
    for row in data["rows"]:
        loans = [r for r in source if r["origination_date"] == row["period"]]
        assert loans
        for mid in NEW:
            spec = app.repo.catalog.metrics[mid]
            ids = {r["loan_id"] for r in loans}
            target = add_month(row["period"], spec["horizon"])[:7]
            bad = sum(
                r["loan_id"] in ids
                and r["snapshot_date"].startswith(target)
                and r["status"] == "active"
                and r["days_past_due"] >= spec["threshold"]
                for r in observations
            )
            evidence = row["_evidence"][mid]
            assert row[mid] == pytest.approx(bad / len(loans))
            assert evidence["numerator"] == bad and evidence["denominator"] == len(loans)
            assert evidence["status"] == "AVAILABLE"
    # Closure remains in denominator; cure affects this MOB rather than ever-DPD.
    jan = next(r for r in data["rows"] if r["period"] == "2025-01-01")
    assert jan["npl30_2mob_account_rate"] == pytest.approx(3 / 5)
    assert jan["npl30_3mob_account_rate"] == pytest.approx(1 / 5)


def test_pooling_money_difference_and_immaturity(counts_app):
    app = counts_app
    pooled = app.engine.run(
        Plan(view="segments", metrics=["npl30_2mob_account_rate", "npl30_2mob"], mature_only=True)
    )
    row = pooled["rows"][0]
    assert row["npl30_2mob_account_rate"] == pytest.approx(3 / 7)
    assert row["npl30_2mob_account_rate"] != pytest.approx(row["npl30_2mob"])
    all_rows = app.engine.run(Plan(metrics=["npl30_2mob_account_rate"]))["rows"]
    young = next(r for r in all_rows if r["period"] == "2026-05-01")
    assert young["_evidence"]["npl30_2mob_account_rate"]["status"] == "PRELIMINARY"
    assert all(
        r["period"] != "2026-05-01"
        for r in app.engine.run(Plan(metrics=NEW, mature_only=True))["rows"]
    )
    empty = app.engine.run(
        Plan(
            view="segments",
            metrics=[NEW[0]],
            filters=[Condition(field="region", op="eq", value="missing")],
        )
    )
    assert empty["rows"][0][NEW[0]] is None


def test_chat_ui_parity_and_filter_only_followup(counts_app):
    app = counts_app
    sid = app.new_session()["id"]
    app.provider.queue.append(
        {
            "kind": "analysis",
            "actions": [
                {"type": "metrics", "mode": "replace", "ids": [NEW[0]]},
                {"type": "options", "mature_only": True},
            ],
        }
    )
    with TestClient(create_app(app)) as client:
        chat = client.post(
            "/api/chat",
            json={"session_id": sid, "message": "Покажи NPL30@2 долю в штуках по зрелым"},
        ).json()
        assert chat["kind"] == "analysis", chat
        direct = client.post("/api/analyze", json={"session_id": sid, "plan": chat["plan"]}).json()
        assert direct["analysis"]["rows"] == chat["analysis"]["rows"]
        app.provider.queue.append(
            {
                "kind": "analysis",
                "actions": [
                    {
                        "type": "filter",
                        "mode": "set",
                        "field": "region",
                        "conditions": [{"field": "region", "op": "eq", "value": "2025-01-01"}],
                    }
                ],
            }
        )
        follow = client.post(
            "/api/chat",
            json={"session_id": sid, "message": "Только январские выдачи, метрику сохрани"},
        ).json()
        assert follow["plan"]["metrics"] == [NEW[0]] and follow["plan"]["mature_only"]
        assert follow["analysis"]["rows"][0][NEW[0]] == pytest.approx(3 / 5)


@pytest.mark.parametrize(
    "message",
    [
        "NPL30@2 доля в штуках",
        "Покажи долю NPL30@2 по количеству",
        "NPL30+@2, доля по количеству",
        "NPL30@2 по количеству",
        "Доля договоров NPL30@2",
    ],
)
def test_registered_planner_selects_percentage_not_absolute_count(counts_app, monkeypatch, message):
    from portfolio.provider import GigaProvider, PlanEdit

    monkeypatch.setenv("GIGACHAT_CLOUD_KEY", "")
    provider = GigaProvider(lambda e: None, mode="cloudru")
    try:
        catalog = counts_app.repo.catalog.public()
        actions = provider._compile_edit(
            {
                "message": message,
                "catalog": catalog,
                "accepted_plan": Plan(metrics=["issued_amount"]).model_dump(),
            },
            PlanEdit(
                operation_summary="",
                metric_operation="replace",
                metric_names=[catalog["metrics"][NEW[0]]["selection_label"]],
            ),
        )
        assert actions[-1].ids == [NEW[0]]
        with pytest.raises(ValueError):
            provider._compile_edit(
                {
                    "message": "Покажи NPL30@2",
                    "catalog": catalog,
                    "accepted_plan": Plan(metrics=["issued_amount"]).model_dump(),
                },
                PlanEdit(
                    operation_summary="",
                    metric_operation="replace",
                    metric_names=[catalog["metrics"][NEW[0]]["selection_label"]],
                ),
            )
    finally:
        provider.close()


def test_new_metric_is_available_for_existing_session_without_mutating_history(
    counts_app, tmp_path
):
    import copy

    old_catalog = copy.deepcopy(Catalog().data)
    for mid in NEW:
        old_catalog["metrics"].pop(mid)
    path = tmp_path / "previous-registry.sqlite"
    repo = Repository(path, Catalog(data=old_catalog))
    # Re-encode real imported facts with upload units.
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for role in repo.catalog.tables:
            text = io.StringIO()
            fields = repo.catalog.tables[role]["fields"]
            writer = csv.DictWriter(text, fieldnames=[f["name"] for f in fields.values()])
            writer.writeheader()
            for row in counts_app.repo.records(role):
                row = dict(row)
                for spec in fields.values():
                    if spec["type"] == "MONEY" and row[spec["name"]] is not None:
                        row[spec["name"]] /= 100
                writer.writerow(row)
            archive.writestr(role + ".csv", text.getvalue())
    first = Application(repo, ScriptedProvider())
    first.upload(buffer.getvalue())
    state = first.new_session()
    old_snapshot = state["snapshot_id"]
    frozen = copy.deepcopy(first.archive.artifact(state["analysis_id"]))
    first.checkpoint_conn.close()
    first.repo.db.close()
    current = Application(Repository(path, Catalog()), ScriptedProvider())
    try:
        result = current.analyze(state["id"], Plan(metrics=[NEW[0]], mature_only=True))
        assert result["analysis"]["snapshot_id"] != old_snapshot
        assert result["analysis"]["metric_versions"][NEW[0]] == "1.0"
        assert current.archive.artifact(state["analysis_id"]) == frozen
        assert (
            current.archive.snapshot(old_snapshot)["sources"]
            == current.archive.snapshot(result["analysis"]["snapshot_id"])["sources"]
        )
        with pytest.raises(ValueError):
            current.analyze(state["id"], Plan(metrics=[NEW[0]], snapshot_id=old_snapshot))
    finally:
        current.checkpoint_conn.close()
        current.repo.db.close()
