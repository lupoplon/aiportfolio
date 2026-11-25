"""Registered application components; dates and eligibility stay explicit."""

def measure(members, spec, catalog):
    n = len(members)
    approved = sum(r[catalog.col("decision", "applications")] in (1, 2) for r in members)
    ratio = spec["op"] == "approval_ratio"
    numerator, denominator = (approved, n) if ratio else (n, None)
    return {"value": numerator / n if ratio and n else None if not n else numerator,
            "numerator": numerator, "denominator": denominator, "sample": n,
            "status": "AVAILABLE" if n else "NO_OBSERVATIONS", "component": numerator}


def select(engine, plan, *, loans=None):
    """Attach the optional, unambiguous credit projection without repeating requests."""
    from collections import defaultdict
    from .engine import condition_matches

    catalog = engine.c
    credits = defaultdict(list)
    for loan in engine.loans if loans is None else loans:
        credits[loan[catalog.col("application_id")]].append(loan)
    application_names = {spec["name"] for spec in catalog.tables["applications"]["fields"].values()}
    selected = []
    for application in engine._rows("applications"):
        row = dict(application)
        linked = credits[row[catalog.col("application_id", "applications")]]
        if len(linked) == 1:
            row.update({key: value for key, value in linked[0].items() if key not in application_names})
        if all(condition_matches(row.get(item.field), item.op, item.value) for item in plan.filters):
            selected.append(row)
    return selected
