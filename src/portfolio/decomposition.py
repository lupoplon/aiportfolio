"""Descriptive symmetric decomposition of a ratio over disjoint groups."""

from collections import defaultdict


def decompose_groups(engine, first, last, spec, plan, key, method, min_n=1):
    def grouped(rows):
        members = defaultdict(list)
        for row in rows:
            members[key(row)].append(row)
        return {
            k: engine.measure(values, spec, engine.coverage, plan) for k, values in members.items()
        }

    a, b = grouped(first), grouped(last)
    if not a or set(a) != set(b):
        return {
            "status": "UNAVAILABLE",
            "method": method,
            "missing_inputs": ["common_nonempty_group_support"],
            "unmatched_start_groups": [list(k) for k in a.keys() - b.keys()],
            "unmatched_end_groups": [list(k) for k in b.keys() - a.keys()],
        }
    insufficient = [
        {"group": list(k), "n_start": a[k]["sample"], "n_end": b[k]["sample"]}
        for k in a
        if min(a[k]["sample"], b[k]["sample"]) < min_n
        or a[k]["status"] != "AVAILABLE"
        or b[k]["status"] != "AVAILABLE"
    ]
    if insufficient:
        return {
            "status": "INSUFFICIENT_DATA",
            "method": method,
            "excluded_groups": insufficient,
            "missing_inputs": ["sufficient_eligible_observations_in_each_disjoint_cell"],
        }
    da = sum(e["denominator"] for e in a.values())
    db = sum(e["denominator"] for e in b.values())
    components = []
    for k in sorted(a, key=str):
        w0 = a[k]["denominator"] / da
        w1 = b[k]["denominator"] / db
        v0 = a[k]["value"]
        v1 = b[k]["value"]
        mix = (w1 - w0) * (v1 + v0) / 2
        within = (v1 - v0) * (w1 + w0) / 2
        components.append(
            {
                "group": list(k),
                "n_start": a[k]["sample"],
                "n_end": b[k]["sample"],
                "start": a[k],
                "end": b[k],
                "mix": mix,
                "within": within,
                "contribution": mix + within,
            }
        )
    start = sum(e["numerator"] for e in a.values()) / da
    end = sum(e["numerator"] for e in b.values()) / db
    mix = sum(c["mix"] for c in components)
    within = sum(c["within"] for c in components)
    return {
        "status": "AVAILABLE",
        "method": method,
        "version": "1.0",
        "start_value": start,
        "end_value": end,
        "mix": mix,
        "within": within,
        "total_change": end - start,
        "residual": end - start - mix - within,
        "components": components,
        "unit": "ratio_difference",
        "causal": False,
    }
