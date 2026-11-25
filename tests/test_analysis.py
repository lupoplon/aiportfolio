"""Financial meaning, nonoverlapping partitions and field-name independence."""

import copy
import csv
import io
import zipfile

import pytest

from portfolio.config import Catalog
from portfolio.contracts import Group, Plan
from portfolio.data import Repository
from portfolio.demo import bundles
from portfolio.engine import Engine


def test_fixed_vintage_denominator_closure_cure_and_preliminary(app):
    plan = Plan(view="vintage", metrics=["issued_amount", "npl30_4mob", "npl30_4mob_amount"])
    data = app.engine.run(plan)
    c = app.repo.catalog
    loans = app.engine._rows("loans")
    by_month = {}
    for loan in loans:
        by_month.setdefault(loan[c.col("origination_date")][:7], []).append(loan)
    for row in data["rows"]:
        cohort = by_month[row["period"][:7]]
        original = sum(r[c.col("original_principal_amount")] for r in cohort)
        assert row["issued_amount"] == original
        assert row["_evidence"]["npl30_4mob"]["denominator"] == original
        assert row["npl30_4mob"] == pytest.approx(row["npl30_4mob_amount"] / original)
    assert data["rows"][-1]["_evidence"]["npl30_4mob"]["status"] == "PRELIMINARY"
    # Last observation, not ever-DPD, determines point numerator.
    for loan in loans:
        at = __import__("portfolio.data", fromlist=["add_month"]).add_month(
            loan[c.col("origination_date")], 4
        )
        obs = app.engine._observation(loan, at)
        if obs and obs[c.col("status", "monthly")] == c.data["closed_status"]:
            assert obs[c.col("principal_balance", "monthly")] == 0


def test_calendar_stock_uses_one_date_and_group_contribution_reconciles(app):
    plan = Plan(
        view="calendar",
        metrics=["portfolio_principal_balance", "dpd30_principal_balance", "dpd30_balance_rate"],
        groups=[Group(field="region")],
        contribution=True,
    )
    result = app.engine.run(plan)
    c = app.repo.catalog
    for at in sorted({r["period"] for r in result["rows"]}):
        actual = [r for r in result["rows"] if r["period"] == at]
        source = [
            r
            for r in app.engine._rows("monthly")
            if r[c.col("snapshot_date", "monthly")][:7] == at[:7]
            and r[c.col("status", "monthly")] == c.data["active_status"]
        ]
        total = sum(r[c.col("principal_balance", "monthly")] for r in source)
        assert sum(r["portfolio_principal_balance"] for r in actual) == pytest.approx(total)
        shares = [r["dpd30_principal_balance:contribution"] for r in actual]
        if all(value is not None for value in shares):
            assert sum(shares) == pytest.approx(1)


def test_age_boundaries_joint_origin_groups_and_top_other(app):
    from portfolio.contracts import Band

    age = Group(
        field="borrower_age",
        kind="bands",
        bands=[
            Band(label="<20", upper=20),
            Band(label="20–49", lower=20, upper=50),
            Band(label="50+", lower=50),
        ],
    )
    assert [app.engine._label({"borrower_age": x}, age) for x in [19, 20, 49, 50, None]] == [
        "<20",
        "20–49",
        "20–49",
        "50+",
        "Unknown",
    ]
    plan = Plan(
        view="calendar",
        metrics=["portfolio_principal_balance"],
        groups=[age, Group(field="score", kind="bucket", width=100)],
    )
    full = app.engine.run(plan)
    plan.top_n = 2
    collapsed = app.engine.run(plan)
    assert collapsed["top_membership"] is not None
    for at in {r["period"] for r in full["rows"]}:
        assert sum(
            r["portfolio_principal_balance"] for r in full["rows"] if r["period"] == at
        ) == pytest.approx(
            sum(r["portfolio_principal_balance"] for r in collapsed["rows"] if r["period"] == at)
        )
    assert any(r["borrower_age"] == "Other" for r in collapsed["rows"])
    with pytest.raises(ValueError, match="пересекаются"):
        Group(
            field="borrower_age",
            kind="bands",
            bands=[Band(label="A", upper=50), Band(label="B", lower=20)],
        )


def test_statistics_recompute_other_from_source_not_averages(app):
    from portfolio.contracts import Statistic

    plan = Plan(
        metrics=["issued_loan_count"],
        statistics=[Statistic(field="monthly_salary", op="median")],
        groups=[Group(field="region")],
        top_n=1,
    )
    data = app.engine.run(plan)
    for row in data["rows"]:
        if row["region"] == "Other":
            retained = {x[0] for x in data["top_membership"]}
            source = [
                r
                for r in app.engine.loans
                if r["origination_date"][:7] == row["period"][:7] and r["region"] not in retained
            ]
            expected = app.engine.statistic(source, "monthly_salary", "median")["value"]
            assert row["stat:monthly_salary:median:0.5"] == expected
    e = app.engine.statistic([{"salary": None}, {"salary": 0}], "salary", "median")
    assert e["value"] == 0 and e["observed_sample"] == 1


def test_all_physical_names_and_metric_ids_can_change(tmp_path):
    data = copy.deepcopy(Catalog().data)
    for table in data["tables"].values():
        table["name"] = "renamed_" + table["name"]
        for spec in table["fields"].values():
            spec["name"] = "field_" + spec["name"]
    renamed = {"metric_" + key: value for key, value in data["metrics"].items()}
    for preset in data["presets"].values():
        preset["metrics"] = ["metric_" + key for key in preset["metrics"]]
    data["metrics"] = renamed
    c = Catalog(data=data)
    repo = Repository(tmp_path / "renamed.sqlite", c)
    repo.upload(bundles(c, count=36)["2026-06-01"])
    engine = Engine(repo)
    result = engine.run(engine.overview())
    assert result["rows"] and "metric_issued_amount" in result["rows"][0]
    result = engine.run(
        Plan(
            view="calendar",
            metrics=["metric_dpd30_balance_rate"],
            groups=[Group(field="field_region")],
        )
    )
    assert "field_region" in result["rows"][0]


def rewrite_zip(content, transform):
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content)) as archive, zipfile.ZipFile(output, "w") as new:
        for name in archive.namelist():
            rows = list(csv.DictReader(io.StringIO(archive.read(name).decode())))
            rows = transform(name, rows)
            buf = io.StringIO()
            fields = list(rows[0])
            writer = csv.DictWriter(buf, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
            new.writestr(name, buf.getvalue())
    return output.getvalue()


def test_upload_is_atomic_on_missing_history_and_repeated_upload_is_idempotent(app):
    base = bundles(app.repo.catalog, count=96)["2026-06-01"]
    before = app.repo.metadata()
    bad = rewrite_zip(base, lambda name, rows: rows[1:] if name == "monthly.csv" else rows)

    # Existing rows make an omitted row in a patch harmless. Change a key's date instead.
    def corrupt(name, rows):
        if name == "monthly.csv":
            rows[0]["snapshot_date"] = "2020-01-31"
        return rows

    bad = rewrite_zip(base, corrupt)
    with pytest.raises(ValueError):
        app.upload(bad)
    assert app.repo.metadata() == before
    assert app.upload(base)["revision"] == before["revision"]


def test_nonfinite_money_unknown_decision_and_duplicate_keys_rejected(app):
    base = bundles(app.repo.catalog, count=96)["2026-06-01"]
    for source, field, value in [
        ("monthly.csv", "principal_balance", "NaN"),
        ("applications.csv", "decision", "7"),
    ]:

        def corrupt(name, rows):
            if name == source:
                rows[0][field] = value
            return rows

        with pytest.raises(ValueError):
            app.upload(rewrite_zip(base, corrupt))
    with pytest.raises(ValueError, match="Повтор ключа"):
        app.upload(
            rewrite_zip(base, lambda name, rows: rows + [rows[0]] if name == "loans.csv" else rows)
        )


def test_mixed_axes_and_unknown_metric_do_not_calculate(app):
    with pytest.raises(ValueError, match="оси"):
        app.engine.run(Plan(view="calendar", metrics=["npl30_4mob"]))
    with pytest.raises(ValueError, match="Неизвестная"):
        app.engine.run(Plan(metrics=["new_formula"]))


def test_point_mob_cure_closed_and_zero_balance_account_are_distinct(tmp_path):
    """Four loans of 100 RUB: closure, cure, bad zero balance, bad 50 balance."""
    import calendar
    from datetime import date

    c = Catalog()
    apps = []
    loans = []
    monthly = []
    for i in range(4):
        apps.append(
            dict(
                application_id=str(i),
                customer_id=str(i),
                application_date="2025-01-01",
                decision=2,
                product="POS",
            )
        )
        loans.append(
            dict(
                loan_id=str(i),
                application_id=str(i),
                customer_id=str(i),
                origination_date="2025-01-01",
                original_principal_amount=100,
                interest_rate=0.2,
                original_term_months=12,
                product="POS",
            )
        )
        for m in range(1, 6):
            if i == 0 and m > 2:
                continue
            closed = i == 0 and m == 2
            dpd = 40 if (i == 1 and m == 3) or (i in {2, 3} and m == 5) else 0
            balance = 0 if closed or (i == 2 and m == 5) else 50 if i == 3 and m == 5 else 100
            monthly.append(
                dict(
                    loan_id=str(i),
                    snapshot_date=date(2025, m, calendar.monthrange(2025, m)[1]).isoformat(),
                    principal_balance=balance,
                    days_past_due=dpd,
                    status="closed" if closed else "active",
                )
            )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for role, rows in [("applications", apps), ("loans", loans), ("monthly", monthly)]:
            out = io.StringIO()
            headers = [v["name"] for v in c.tables[role]["fields"].values()]
            writer = csv.DictWriter(out, fieldnames=headers)
            writer.writeheader()
            writer.writerows(rows)
            archive.writestr(c.table(role) + ".csv", out.getvalue())
    repo = Repository(tmp_path / "facts.sqlite", c)
    repo.upload(buffer.getvalue())
    engine = Engine(repo)
    result = engine.run(
        Plan(
            metrics=[
                "issued_amount",
                "npl30_4mob",
                "npl30_4mob_amount",
                "npl30_4mob_count",
                "vintage_dpd30_amount_rate",
            ]
        )
    )
    row = result["rows"][0]
    assert row["issued_amount"] == 400
    assert row["npl30_4mob_amount"] == 50
    assert row["npl30_4mob_count"] == 2
    assert row["npl30_4mob"] == 0.125
    assert row["vintage_dpd30_amount_rate"] == 0.75
    assert row["_evidence"]["npl30_4mob"]["status"] == "AVAILABLE"


def test_sql_current_scope_respects_vintage_period(app):
    plan = Plan(metrics=["issued_loan_count"], period_from="2026-05-01", period_to="2026-06-01")
    result = app.sql.run("SELECT COUNT(*) AS n FROM loans", plan)
    expected = sum(
        "2026-05-01" <= r["origination_date"] < "2026-07-01" for r in app.engine._rows("loans")
    )
    assert result["rows"][0]["n"] == expected


def test_reserved_display_labels_never_merge_real_categories_with_unknown_or_other(app):
    c = app.repo.catalog
    table = c.table("loans")
    rows = app.repo.records("loans")
    for row, value in zip(rows[:3], ["Unknown", "Other", None]):
        app.repo.db.execute(
            f'UPDATE "{table}" SET "{c.col("region")}"=? WHERE "{c.col("loan_id")}"=?',
            (value, row[c.col("loan_id")]),
        )
    app.repo.db.commit()
    plan = Plan(
        view="calendar", metrics=["portfolio_principal_balance"], groups=[Group(field="region")]
    )
    full = app.engine.run(plan)
    labels = {r["region"] for r in full["rows"]}
    assert "Unknown" in labels and "Unknown [1]" in labels
    plan.top_n = 1
    collapsed = app.engine.run(plan)
    for at in {r["period"] for r in full["rows"]}:
        expected = sum(r["portfolio_principal_balance"] for r in full["rows"] if r["period"] == at)
        actual = sum(
            r["portfolio_principal_balance"] for r in collapsed["rows"] if r["period"] == at
        )
        assert actual == pytest.approx(expected)


def test_new_optional_field_is_available_without_core_changes_or_imputation(tmp_path):
    path = tmp_path / "extended.sqlite"
    c = Catalog()
    original = Repository(path, c)
    original.upload(bundles(c, count=36)["2026-06-01"])
    original.db.close()
    data = copy.deepcopy(c.data)
    data["tables"]["loans"]["fields"]["new_feature"] = {
        "name": "bureau_mark",
        "type": "INTEGER",
        "required": False,
        "title": "Новый признак",
    }
    data["dimensions"].append("new_feature")
    extended = Repository(path, Catalog(data=data))
    engine = Engine(extended)
    result = engine.run(Plan(metrics=["issued_amount"], groups=[Group(field="bureau_mark")]))
    assert result["rows"] and all(r["bureau_mark"] == "Unknown" for r in result["rows"])
    assert all(r["bureau_mark"] is None for r in extended.records("loans"))


def test_top_n_default_ranks_last_available_date_and_freezes_membership(app):
    c = app.repo.catalog
    loans = {r[c.col("loan_id")]: r for r in app.repo.records("loans")}
    first, last = sorted({r[c.col("region")] for r in loans.values()})[:2]
    latest = app.repo.metadata()["coverage"]
    updates = []
    for row in app.repo.records("monthly"):
        region = loans[row[c.col("loan_id", "monthly")]][c.col("region")]
        at = row[c.col("snapshot_date", "monthly")]
        value = (
            (1 if region == first else 100000 if region == last else 0)
            if at == latest
            else (1000000 if region == first else 1 if region == last else 0)
        )
        if row[c.col("status", "monthly")] == c.data["closed_status"]:
            value = 0
        updates.append((value, row[c.col("loan_id", "monthly")], at))
    app.repo.db.executemany(
        f'UPDATE "{c.table("monthly")}" SET "{c.col("principal_balance", "monthly")}"=? WHERE "{c.col("loan_id", "monthly")}"=? AND "{c.col("snapshot_date", "monthly")}"=?',
        updates,
    )
    app.repo.db.commit()
    data = app.engine.run(
        Plan(
            view="calendar",
            metrics=["portfolio_principal_balance"],
            groups=[Group(field="region")],
            top_n=1,
            rank_metric="portfolio_principal_balance",
        )
    )
    assert data["top_membership"] == [(last,)]
    assert data["ranking"]["date"] == latest[:7] + "-01"
    assert {row["region"] for row in data["rows"]} <= {last, "Other"}


def test_group_boundaries_are_validated_against_registered_field_types(app):
    from portfolio.contracts import Band

    for field, boundary in [("borrower_age", "20"), ("origination_date", 18617)]:
        plan = Plan(
            metrics=["issued_amount"],
            groups=[
                Group(field=field, kind="bands", bands=[Band(label="segment", upper=boundary)])
            ],
        )
        with pytest.raises(ValueError):
            app.engine.validate(plan)


def test_segments_pool_vintages_before_ratio_and_rank_all(app):
    from portfolio.contracts import OptionsAction, WindowAction

    base = Plan(
        view="vintage",
        metrics=["issued_amount", "npl30_4mob"],
        groups=[Group(field="borrower_age", kind="bucket", width=10)],
    )
    cohorts = app.engine.run(base)["rows"]
    plan = base.model_copy(update={"view": "segments", "rank_metric": "npl30_4mob"})
    plan = app.apply(plan, [WindowAction(type="window", last_months=6)])
    result = app.engine.run(plan)
    assert not any(c["id"] == "period" for c in result["columns"])
    assert len(result["rows"]) == len({r["borrower_age"] for r in result["rows"]})
    for row in result["rows"]:
        source = [
            r
            for r in cohorts
            if r["borrower_age"] == row["borrower_age"]
            and plan.period_from <= r["period"] <= plan.period_to
        ]
        assert row["issued_amount"] == pytest.approx(sum(r["issued_amount"] for r in source))
        numerator = sum(r["_evidence"]["npl30_4mob"]["numerator"] for r in source)
        denominator = sum(r["_evidence"]["npl30_4mob"]["denominator"] for r in source)
        assert row["npl30_4mob"] == pytest.approx(numerator / denominator)
    scores = [r["npl30_4mob"] for r in result["rows"] if r["npl30_4mob"] is not None]
    assert scores == sorted(scores, reverse=True)
    top = app.engine.run(app.apply(plan, [OptionsAction(type="options", top_n=2)]))
    assert len(top["top_membership"]) == 2
    assert sum(r["issued_amount"] for r in top["rows"]) == pytest.approx(
        sum(r["issued_amount"] for r in result["rows"])
    )


def test_segments_stock_uses_latest_snapshot_and_origination_window(app):
    plan = Plan(
        view="segments",
        metrics=["portfolio_principal_balance"],
        period_from="2025-01-01",
        period_to="2025-06-01",
    )
    result = app.engine.run(plan)
    c = app.repo.catalog
    loans = app.engine._rows("loans")
    ids = {
        r[c.col("loan_id")]
        for r in loans
        if "2025-01" <= r[c.col("origination_date")][:7] <= "2025-06"
    }
    source = [
        r
        for r in app.engine._rows("monthly")
        if r[c.col("loan_id", "monthly")] in ids
        and r[c.col("snapshot_date", "monthly")][:7] == result["coverage"][:7]
        and r[c.col("status", "monthly")] == c.data["active_status"]
    ]
    assert source
    assert len(result["rows"]) == 1
    assert result["rows"][0]["portfolio_principal_balance"] == pytest.approx(
        sum(r[c.col("principal_balance", "monthly")] for r in source)
    )


@pytest.mark.parametrize("cutoff", [None, "2026-04-01"])
def test_date_groups_are_not_other_when_top_limit_covers_all(app, cutoff):
    from portfolio.contracts import Condition

    filters = [Condition(field="origination_date", op="gte", value=cutoff)] if cutoff else []
    plan = Plan(
        view="vintage",
        metrics=["issued_amount"],
        groups=[Group(field="origination_date")],
        filters=filters,
    )
    full = app.engine.run(plan)
    count = len({row["origination_date"] for row in full["rows"]})
    limited = app.engine.run(plan.model_copy(update={"top_n": max(1, count)}))
    assert limited["rows"] == full["rows"]
    assert all(not row["origination_date"].startswith("Other") for row in limited["rows"])
    if cutoff:
        assert all(row["origination_date"] >= cutoff for row in limited["rows"])


def test_other_preserves_origination_filter_and_totals(app):
    from portfolio.contracts import Condition

    plan = Plan(
        view="vintage",
        metrics=["issued_amount"],
        groups=[Group(field="origination_date")],
        filters=[Condition(field="origination_date", op="gte", value="2026-04-01")],
    )
    full = app.engine.run(plan)
    limited = app.engine.run(plan.model_copy(update={"top_n": 1}))
    for period in {row["period"] for row in full["rows"]}:
        assert sum(
            row["issued_amount"] for row in limited["rows"] if row["period"] == period
        ) == pytest.approx(
            sum(row["issued_amount"] for row in full["rows"] if row["period"] == period)
        )
    assert all(row["period"] >= "2026-04-01" for row in limited["rows"])


def test_date_interval_choices_come_from_actual_facts(app):
    dates = sorted(
        {
            row["origination_date"]
            for row in app.engine._rows("loans")
            if row["origination_date"] is not None
        }
    )
    assert app.engine.controls()["fields"]["origination_date"]["values"] == dates


def test_synthetic_arrears_start_after_first_payment_and_follow_elapsed_days():
    from datetime import date

    from portfolio.data import add_month

    archive = zipfile.ZipFile(io.BytesIO(bundles(count=64)["2026-09-01"]))
    loans = {
        r["loan_id"]: r for r in csv.DictReader(io.StringIO(archive.read("loans.csv").decode()))
    }
    seen_arrears = False
    for row in csv.DictReader(io.StringIO(archive.read("monthly.csv").decode())):
        origin = loans[row["loan_id"]]["origination_date"]
        due = date.fromisoformat(add_month(origin, 1))
        observed = date.fromisoformat(row["snapshot_date"])
        dpd = int(row["days_past_due"])
        assert 0 <= dpd <= max(0, (observed - due).days)
        if row["snapshot_date"][:7] == origin[:7]:
            assert dpd == 0
        seen_arrears |= dpd > 0
    assert seen_arrears
