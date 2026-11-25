"""Inclusive overdue episodes -> observed DPD at each reporting date."""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import pairwise

METHOD = {
    "version": "2.0",
    "combination": "max_monthly_overdue",
    "first_day_dpd": 1,
    "end_inclusive": True,
    "open_end_for_history": "observation_date",
}
START, END = "overdue_start_date", "overdue_end_date"


def duration(start: str, end: str | None, *, as_of: str | None = None) -> int:
    finish_date = end or as_of
    finish = date.fromisoformat(finish_date) if finish_date is not None else date.today()
    begin = date.fromisoformat(start)
    if finish < begin:
        raise ValueError("INVALID_INTERVAL: окончание раньше начала")
    return (finish - begin).days + 1


def parse_dpd(raw):
    if raw is None or not str(raw).strip():
        return None
    try:
        value = Decimal(str(raw))
        if (
            not value.is_finite() or value < 0 or value > 2**63 - 1
            or value != value.to_integral_value()
        ):
            raise ValueError("TARGET_INVALID: DPD должен быть неотрицательным целым")
        return int(value)
    except InvalidOperation as exc:
        raise ValueError("TARGET_INVALID: DPD должен быть числом") from exc


def apply_overdues(loans, monthly, episodes, catalog):
    loan_key, client_key = catalog.col("loan_id"), catalog.col("customer_id")
    monthly_loan = catalog.col("loan_id", "monthly")
    at_key = catalog.col("snapshot_date", "monthly")
    dpd_key = catalog.col("days_past_due", "monthly")
    by_loan = {r[loan_key]: r for r in loans}
    indexed = defaultdict(list)
    for episode in episodes:
        key = episode[loan_key]
        if key not in by_loan:
            raise ValueError("JOIN_MISSING: просрочка ссылается на неизвестный кредит")
        loan = by_loan[key]
        if episode[client_key] != loan[client_key]:
            raise ValueError("CUSTOMER_MISMATCH: клиент просрочки и выдачи различается")
        start = date.fromisoformat(episode[START])
        end = date.fromisoformat(episode[END]) if episode[END] else None
        if start < date.fromisoformat(loan[catalog.col("origination_date")]):
            raise ValueError("BEFORE_ORIGINATION: просрочка раньше выдачи")
        if end is not None and end < start:
            raise ValueError("INVALID_INTERVAL: окончание раньше начала")
        indexed[key].append((start, end))
    starts = {}
    for key, intervals in indexed.items():
        intervals.sort(key=lambda p: p[0])
        for previous, current in pairwise(intervals):
            if previous[1] is None or current[0] <= previous[1]:
                raise ValueError("OVERLAPPING_INTERVALS: периоды одного кредита пересекаются")
        starts[key] = [s for s, _ in intervals]
    observed_bad = 0
    components = []
    for row in monthly:
        key = row[monthly_loan]
        if key not in by_loan:
            raise ValueError("JOIN_MISSING: срез ссылается на неизвестный кредит")
        at = date.fromisoformat(row[at_key])
        index = bisect_right(starts.get(key, []), at) - 1
        days = 0
        if index >= 0:
            start, end = indexed[key][index]
            if end is None or at <= end:
                days = (at - start).days + 1
        monthly_dpd = parse_dpd(row.get(dpd_key))
        final = max(monthly_dpd or 0, days)
        row[dpd_key] = str(final)
        components.append({
            "loan_id": key, "observation_date": row[at_key],
            "dpd_monthly": monthly_dpd, "dpd_overdue": days, "dpd_final": final,
            "source": "overdue" if monthly_dpd is None or days > monthly_dpd
            else "both" if days == monthly_dpd else "monthly",
        })
        observed_bad += int(final > 0)
    return {
        "method": dict(METHOD),
        "components": components,
        "episode_count": len(episodes),
        "open_episodes": sum(r[END] is None for r in episodes),
        "observations": len(monthly),
        "overdue_observations": observed_bad,
    }
