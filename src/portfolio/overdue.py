"""Inclusive overdue episodes -> observed DPD at each reporting date."""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from datetime import date
from itertools import pairwise

METHOD = {
    "version": "1.0",
    "first_day_dpd": 1,
    "end_inclusive": True,
    "open_end_for_history": "observation_date",
}
START, END = "overdue_start_date", "overdue_end_date"


def duration(start: str, end: str | None, *, as_of: str | None = None) -> int:
    finish = date.fromisoformat(end or as_of) if (end or as_of) else date.today()
    begin = date.fromisoformat(start)
    if finish < begin:
        raise ValueError("INVALID_INTERVAL: окончание раньше начала")
    return (finish - begin).days + 1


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
        row[dpd_key] = str(days)
        observed_bad += int(days > 0)
    return {
        "method": dict(METHOD),
        "episode_count": len(episodes),
        "open_episodes": sum(r[END] is None for r in episodes),
        "observations": len(monthly),
        "overdue_observations": observed_bad,
    }
