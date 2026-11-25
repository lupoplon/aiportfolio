"""Registered application-grain metrics using the common selection semantics."""

from collections import defaultdict

from .engine import condition_matches
from .periods import month


def run(engine, plan):
    c = engine.c
    if any(c.metrics[mid]["family"] != "application" for mid in plan.metrics) or plan.statistics:
        raise ValueError("Заявки и кредиты требуют отдельных grain-планов")
    engine.validate(plan)
    rows = engine._rows("applications")
    for item in [*plan.filters, *plan.groups]:
        c.field(item.field, "applications")
    selected = [
        r
        for r in rows
        if all(condition_matches(r.get(f.field), f.op, f.value) for f in plan.filters)
        and (
            not plan.period_from
            or month(r[c.col("application_date", "applications")]) >= month(plan.period_from)
        )
        and (
            not plan.period_to
            or month(r[c.col("application_date", "applications")]) <= month(plan.period_to)
        )
    ]
    buckets = defaultdict(list)
    for r in selected:
        at = (
            month(r[c.col("application_date", "applications")])
            if plan.view != "segments"
            else month(engine.repo.metadata()["coverage"])
        )
        key = (at, tuple(engine._label(r, g) for g in plan.groups))
        buckets[key].append(r)
    result = []
    for (at, key), members in sorted(buckets.items()):
        if len(members) < plan.min_sample:
            continue
        evidence = {}
        for mid in plan.metrics:
            approved = sum(r[c.col("decision", "applications")] in (1, 2) for r in members)
            numerator = approved if c.metrics[mid]["op"] == "approval_ratio" else len(members)
            denominator = len(members) if c.metrics[mid]["op"] == "approval_ratio" else None
            evidence[mid] = {
                "value": numerator / denominator if denominator else numerator,
                "numerator": numerator,
                "denominator": denominator,
                "sample": len(members),
                "status": "AVAILABLE",
                "component": numerator,
            }
        result.append(
            {
                "period": at,
                **{g.field: v for g, v in zip(plan.groups, key)},
                **{mid: e["value"] for mid, e in evidence.items()},
                "_sample": len(members),
                "_evidence": evidence,
            }
        )
    columns = (
        [{"id": "period", "title": "Месяц заявки", "unit": "date"}]
        if plan.view != "segments"
        else []
    )
    columns += [{"id": g.field, "title": g.field, "unit": "category"} for g in plan.groups]
    columns += [
        {"id": mid, "title": c.metrics[mid]["title"], "unit": c.metrics[mid]["unit"]}
        for mid in plan.metrics
    ]
    return {
        "plan": plan.model_dump(),
        "columns": columns,
        "rows": result,
        "changes": [],
        "coverage": engine.repo.metadata()["coverage"],
        "revision": engine.repo.metadata()["revision"],
        "top_membership": None,
        "ranking": None,
        "warnings": [],
    }
