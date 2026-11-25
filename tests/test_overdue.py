"""Overdue episodes use inclusive dates and point-in-time DPD, never monthly ffill."""

import csv
import io
import zipfile

import pytest

from portfolio.config import Catalog
from portfolio.overdue import apply_overdues, duration
from portfolio.preparation import assemble, encode_csv


def loan():
    return {"loan_id": "L1", "customer_id": "C1", "origination_date": "2026-01-01"}


def episode(start="2026-01-10", end=None, **changes):
    return {
        "loan_id": "L1",
        "customer_id": "C1",
        "overdue_start_date": start,
        "overdue_end_date": end,
    } | changes


def observations(*dates):
    return [{"loan_id": "L1", "snapshot_date": d, "status": "active"} for d in dates]


def test_inclusive_duration_and_historical_open_end():
    assert duration("2026-01-10", "2026-01-10") == 1
    assert duration("2026-01-10", "2026-01-11") == 2
    assert duration("2026-01-10", None, as_of="2026-01-31") == 22
    rows = observations("2026-01-09", "2026-01-10", "2026-01-11", "2026-01-31", "2026-02-01")
    apply_overdues([loan()], rows, [episode(end="2026-01-31")], Catalog())
    assert [r["days_past_due"] for r in rows] == ["0", "1", "2", "22", "0"]


def test_multiple_episodes_reset_without_join_multiplication():
    rows = observations("2026-01-31", "2026-02-28", "2026-03-31")
    result = apply_overdues(
        [loan()], rows, [episode(end="2026-02-01"), episode("2026-03-30")], Catalog()
    )
    assert len(rows) == 3
    assert [r["days_past_due"] for r in rows] == ["22", "0", "2"]
    assert result["episode_count"] == 2


@pytest.mark.parametrize(
    "episodes,reason",
    [
        ([episode(end="2026-01-09")], "INVALID_INTERVAL"),
        ([episode(end="2026-02-01"), episode("2026-02-01")], "OVERLAPPING_INTERVALS"),
        ([episode(), episode("2026-02-01")], "OVERLAPPING_INTERVALS"),
        ([episode(loan_id="unknown")], "JOIN_MISSING"),
        ([episode(customer_id="wrong")], "CUSTOMER_MISMATCH"),
        ([episode("2025-12-31")], "BEFORE_ORIGINATION"),
    ],
)
def test_invalid_episodes_fail(episodes, reason):
    with pytest.raises(ValueError, match=reason):
        apply_overdues([loan()], observations("2026-01-31"), episodes, Catalog())


def test_empty_episodes_produce_zero_dpd():
    rows = observations("2026-01-31")
    apply_overdues([loan()], rows, [], Catalog())
    assert rows[0]["days_past_due"] == "0"


def test_assemble_requires_episodes_and_rejects_ready_dpd():
    from portfolio.demo import bundles

    raw = bundles(Catalog(), count=12)["2026-06-01"]
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        sources = {k: z.read(k + ".csv") for k in ("applications", "loans", "monthly")}
    with pytest.raises(ValueError):
        assemble(sources, Catalog())
    monthly = list(csv.DictReader(io.StringIO(sources["monthly"].decode())))
    for r in monthly:
        r.pop("days_past_due")
    sources["monthly"] = encode_csv(monthly, list(monthly[0]))
    with pytest.raises(ValueError, match="FIELD_ABSENT"):
        assemble(sources, Catalog())
    sources["overdue"] = b"customer_id,loan_id,overdue_start_date,overdue_end_date\n"
    result = assemble(sources, Catalog())
    with pytest.raises(ValueError, match="DERIVED_FIELD_NOT_ALLOWED"):
        assemble(
            sources | {"monthly": b"loan_id,snapshot_date,days_past_due\nL1,2026-01-31,0\n"},
            Catalog(),
        )
    assert result["report"]["overdue"]["episode_count"] == 0
    with zipfile.ZipFile(io.BytesIO(result["bundle"])) as z:
        assert all(
            r["days_past_due"] == "0"
            for r in csv.DictReader(io.StringIO(z.read("monthly.csv").decode()))
        )


def test_episode_duplicates_and_customer_header_validation():
    from test_preparation import parts

    source = parts()
    loans = list(csv.DictReader(io.StringIO(source["loans"].decode())))
    item = {
        "customer_id": loans[0]["customer_id"],
        "loan_id": loans[0]["loan_id"],
        "overdue_start_date": loans[0]["origination_date"],
        "overdue_end_date": None,
    }
    result = assemble(source | {"overdue": encode_csv([item, item], list(item))}, Catalog())
    assert result["report"]["duplicates"]["overdue"] == 1
    assert result["report"]["overdue"]["episode_count"] == 1
    with pytest.raises(ValueError, match="FIELD_ABSENT"):
        assemble(source | {"overdue": b"loan_id,overdue_start_date,overdue_end_date\n"}, Catalog())


def test_open_period_uses_each_snapshot_not_wall_clock_and_closed_period_stops():
    from test_preparation import parts

    from portfolio.contracts import Plan
    from portfolio.data import Repository
    from portfolio.engine import Engine

    source = parts()
    loans = list(csv.DictReader(io.StringIO(source["loans"].decode())))
    first = loans[0]
    # Start on origination: every end-of-month observation has an independent elapsed duration.
    item = {
        "customer_id": first["customer_id"],
        "loan_id": first["loan_id"],
        "overdue_start_date": first["origination_date"],
        "overdue_end_date": None,
    }
    result = assemble(source | {"overdue": encode_csv([item], list(item))}, Catalog())
    rows = list(csv.DictReader(io.StringIO(result["tables"]["monthly.csv"].decode())))
    selected = [r for r in rows if r["loan_id"] == first["loan_id"]]
    assert all(
        int(r["days_past_due"])
        == duration(item["overdue_start_date"], None, as_of=r["snapshot_date"])
        for r in selected
    )
    repo = Repository(":memory:", Catalog())
    try:
        repo.upload(result["bundle"])
        data = Engine(repo).run(Plan(view="calendar", metrics=["dpd30_principal_balance"]))
        assert any(r["dpd30_principal_balance"] > 0 for r in data["rows"])
    finally:
        repo.db.close()
