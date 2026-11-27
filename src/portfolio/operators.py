"""Deterministic operators over the existing Engine and registered definitions.

No LLM, SQL generation or forecast imputation is used in these calculations.
"""

from __future__ import annotations

import math
from collections import defaultdict
from itertools import combinations, product

import numpy as np

from .decomposition import decompose_groups
from .engine import condition_matches
from .identity import canonical
from .periods import add_month, mob, month


def matches(row, predicate):
    return all(condition_matches(row.get(f["field"]), f["op"], f.get("value")) for f in predicate)


def segment_name(predicate):
    """Readable name derived from the actual predicate, never a fixture result."""
    parts = []
    for f in predicate:
        if f["op"] == "eq":
            parts.append(
                str(f["value"]) if f["field"] == "channel" else f["field"] + "_" + str(f["value"])
            )
        elif f["field"] == "score" and f["op"] == "gte":
            parts.append("score_" + format(f["value"], "g"))
        elif f["field"] == "score" and f["op"] == "lt":
            parts.append(format(f["value"], "g"))
        else:
            parts.append(f["field"] + "_" + f["op"] + "_" + str(f.get("value")))
    return "_".join(parts) + "@1"


def metric_ref(engine, plan, requested=None):
    candidates = [
        mid
        for mid in plan.metrics
        if engine.c.metrics.get(mid, {}).get("family") == "point"
        and engine.c.metrics[mid].get("op") == "ratio"
    ]
    mid = requested or (
        "npl30_4mob"
        if "npl30_4mob" in candidates
        else candidates[0]
        if len(candidates) == 1
        else "npl30_4mob"
    )
    spec = engine.c.metrics.get(mid)
    if not spec or spec["family"] != "point" or spec["op"] != "ratio":
        raise ValueError("Оператор требует зарегистрированную point-at-MOB ratio метрику")
    return mid, spec


def population(engine, plan, spec, mature=True):
    engine.validate(
        plan.model_copy(
            update={
                "metrics": [next(iter(engine.c.metrics))],
                "rank_metric": None,
                "view": "segments",
                "statistics": [],
            }
        )
    )
    engine._load()
    rows = engine.selected(plan)
    origin = engine.c.col("origination_date")
    rows = [
        r
        for r in rows
        if (not plan.period_from or month(r[origin]) >= month(plan.period_from))
        and (not plan.period_to or month(r[origin]) <= month(plan.period_to))
    ]
    eligible = []
    excluded = defaultdict(int)
    for r in rows:
        if mature and mob(r[origin], engine.coverage) < spec["horizon"]:
            excluded["IMMATURE_COHORT"] += 1
            continue
        evidence = engine.measure([r], spec, engine.coverage, plan)
        if evidence["status"] != "AVAILABLE":
            excluded[evidence["status"]] += 1
            continue
        eligible.append(r)
    return eligible, dict(excluded)


def atoms(engine, rows, spec, plan):
    return np.array(
        [
            [e["numerator"], e["denominator"]]
            for r in rows
            for e in [engine.measure([r], spec, engine.coverage, plan)]
        ],
        dtype=float,
    ).reshape(-1, 2)


def ratio_interval(values, seed=42, resamples=199):
    if not len(values):
        return None
    rng = np.random.default_rng(seed)
    estimates = []
    for _ in range(resamples):
        draw = values[rng.integers(0, len(values), len(values))]
        estimates.append(float(draw[:, 0].sum() / draw[:, 1].sum()))
    return {
        "lower": float(np.quantile(estimates, 0.025)),
        "upper": float(np.quantile(estimates, 0.975)),
        "seed": seed,
        "resamples": resamples,
        "method": "loan_bootstrap_percentile_95",
    }


def validate_discovery_features(engine, request):
    approved = {"channel", "score", "product", "new_repeat", "region",
                "original_term_months", "partner_id", "policy_version"}
    for role in request.features:
        spec = engine.c.tables["loans"]["fields"].get(role)
        if spec is None or (role not in approved and not spec.get("source")):
            raise ValueError("Недопустимый или отсутствующий признак: " + role)
        if spec.get("present") is False:
            raise ValueError("FIELD_ABSENT: поле отсутствует в снимке: " + role)
        if not spec.get("discovery_enabled", role in approved):
            raise ValueError("DISCOVERY_DISABLED: признак не включён в поиск: " + role)
        if spec["name"] not in engine.c.dimensions():
            raise ValueError("Признак не зарегистрирован для анализа: " + role)


def predicates(engine, rows, request):
    if len(set(request.features)) != len(request.features):
        raise ValueError("Повтор признака")
    if request.score_edges != sorted(set(request.score_edges)):
        raise ValueError("Границы score должны строго возрастать")
    validate_discovery_features(engine, request)
    choices = []
    for role in request.features:
        field = engine.c.col(role)
        if field not in engine.c.dimensions():
            raise ValueError("Признак не зарегистрирован")
        known = {r.get(field) for r in rows if r.get(field) is not None}
        if not known:
            raise ValueError("UNAVAILABLE: нет наблюдаемых значений " + field)
        if role == "score":
            options = [
                [
                    {"field": field, "op": "gte", "value": lo},
                    {"field": field, "op": "lt", "value": hi},
                ]
                for lo, hi in zip(request.score_edges, request.score_edges[1:])
            ]
        else:
            options = [[{"field": field, "op": "eq", "value": v}] for v in sorted(known, key=str)]
        choices.append(options)
    count = sum(
        math.prod(len(choices[i]) for i in indices)
        for depth in range(1, request.max_depth + 1)
        for indices in combinations(range(len(choices)), depth)
    )
    if count > request.max_candidates:
        raise ValueError(f"Поиск {count} кандидатов превышает лимит {request.max_candidates}")
    return [
        [f for option in pair for f in option]
        for depth in range(1, request.max_depth + 1)
        for indices in combinations(range(len(choices)), depth)
        for pair in product(*(choices[i] for i in indices))
    ]


def discover(engine, plan, request):
    validate_discovery_features(engine, request)
    mid, spec = metric_ref(engine, plan, request.metric)
    rows, source_exclusions = population(engine, plan, spec)
    universe = predicates(engine, rows, request) if rows else []
    origin = engine.c.col("origination_date")
    product_key = engine.c.col("product")
    strata = defaultdict(list)
    for r in rows:
        strata[(r[product_key], month(r[origin]), spec["horizon"])].append(r)
    result = []
    excluded = []
    loan_id = engine.c.col("loan_id")
    independent_loans = len({r[engine.c.col("customer_id")] for r in rows}) == len(rows)
    for predicate in universe:
        candidate = [r for r in rows if matches(r, predicate)]
        comparators = [r for r in rows if not matches(r, predicate)]
        entry = {
            "predicate": predicate,
            "segment_ref": segment_name(predicate),
            "sample_n": len(candidate),
            "comparison_n": len(comparators),
        }
        if min(len(candidate), len(comparators)) < request.min_n:
            excluded.append(entry | {"reason": "INSUFFICIENT_SAMPLE"})
            continue
        groups = []
        unmatched = []
        for key, members in sorted(strata.items()):
            a = [r for r in members if matches(r, predicate)]
            b = [r for r in members if not matches(r, predicate)]
            if a and not b:
                unmatched.append({"stratum": list(key), "sample_n": len(a)})
            elif a:
                groups.append((atoms(engine, a, spec, plan), atoms(engine, b, spec, plan)))
        if unmatched or not groups:
            excluded.append(entry | {"reason": "UNMATCHED_STRATA", "unmatched_strata": unmatched})
            continue
        entry["comparison_n"] = sum(len(b) for a, b in groups)
        if entry["comparison_n"] < request.min_n:
            excluded.append(entry | {"reason": "INSUFFICIENT_COMPARATOR_SAMPLE"})
            continue
        n = sum(a[:, 0].sum() for a, b in groups)
        d = sum(a[:, 1].sum() for a, b in groups)
        benchmark = sum(a[:, 1].sum() * (b[:, 0].sum() / b[:, 1].sum()) for a, b in groups) / d
        value = n / d
        delta = value - benchmark
        rng = np.random.default_rng(request.seed)
        draws = []
        for _ in range(request.resamples):
            bn = bd = base = 0.0
            for a, b in groups:
                aa = a[rng.integers(0, len(a), len(a))]
                bb = b[rng.integers(0, len(b), len(b))]
                bn += aa[:, 0].sum()
                bd += aa[:, 1].sum()
                base += aa[:, 1].sum() * bb[:, 0].sum() / bb[:, 1].sum()
            draws.append((bn - base) / bd)
        # Conservative one-sided weighted Hoeffding test. Independent disjoint loans,
        # bounded bad balance/original principal in [0,1], conditioning on exposures.
        variance_bound = 0.0
        bounded = independent_loans
        for a, b in groups:
            bounded &= bool(
                np.all((a[:, 0] >= 0) & (a[:, 0] <= a[:, 1]))
                and np.all((b[:, 0] >= 0) & (b[:, 0] <= b[:, 1]))
            )
            weight = a[:, 1].sum() / d
            variance_bound += float(
                np.sum((a[:, 1] / d) ** 2) + np.sum((weight * b[:, 1] / b[:, 1].sum()) ** 2)
            )
        p = (
            math.exp(-2 * max(0, delta) ** 2 / variance_bound)
            if bounded and variance_bound
            else 1.0
        )
        adjusted = min(1.0, p * len(universe))
        keep = delta > request.min_effect
        if request.multiple_test_policy != "exploratory_no_significance":
            keep &= bounded and adjusted <= request.alpha
        if not keep:
            excluded.append(entry | {"reason": "EFFECT_OR_MULTIPLICITY", "adjusted_p": adjusted})
            continue
        exposures = np.concatenate([a[:, 1] for a, _ in groups])
        square_weight = float(np.sum(exposures ** 2))
        result.append(
            entry
            | {
                "_membership": frozenset(r[loan_id] for r in candidate),
                "metric": mid,
                "metric_value": value,
                "numerator": float(n),
                "denominator": float(d),
                "benchmark": float(benchmark),
                "delta": float(delta),
                "exposure": float(d),
                "effective_sample": float(d ** 2 / square_weight) if square_weight else 0,
                "top3_exposure_share": float(np.sort(exposures)[-3:].sum() / d),
                "excess_bad_exposure": float(n - benchmark * d),
                "impact_unit": engine.c.metrics[mid].get("currency", "RUB"),
                "maturity_status": "MATURE",
                "unmatched_strata": [],
                "uncertainty": {
                    "method": "stratified_loan_bootstrap_difference_95",
                    "seed": request.seed,
                    "resamples": request.resamples,
                    "lower": float(np.quantile(draws, 0.025)),
                    "upper": float(np.quantile(draws, 0.975)),
                },
                "adjusted_p": adjusted
                if request.multiple_test_policy != "exploratory_no_significance"
                else None,
            }
        )
    result.sort(
        key=lambda r: (
            -round(r["excess_bad_exposure"], 8),
            -int(any(f["field"] == engine.c.col("score") for f in r["predicate"])),
            canonical(r["predicate"]),
        )
    )
    distinct = {}
    for entry in result:
        members = entry.pop("_membership")
        if members in distinct:
            distinct[members].setdefault("alternatives", []).append({
                "predicate": entry["predicate"], "segment_ref": entry["segment_ref"],
            })
        else:
            distinct[members] = entry
    result = list(distinct.values())
    top = result[:5]
    membership = list(distinct)[:5]
    union = set().union(*membership) if membership else set()
    union_rows = [r for r in rows if r[engine.c.col("loan_id")] in union]
    union_evidence = engine.measure(union_rows, spec, engine.coverage, plan)
    all_evidence = engine.measure(rows, spec, engine.coverage, plan)
    overlap = {
        "segment_refs": [r["segment_ref"] for r in top],
        "intersection_counts": [[len(a & b) for b in membership] for a in membership],
        "union_sample_n": len(union),
        "union_numerator": union_evidence.get("numerator"),
        "portfolio_numerator": all_evidence.get("numerator"),
        "numerator_share": union_evidence.get("numerator", 0) / all_evidence["numerator"]
        if all_evidence.get("numerator")
        else None,
        "method": "union_of_loan_ids_no_double_counting",
        "change_attribution_status": "UNAVAILABLE_WITHOUT_PERIOD_COMPARISON",
    }
    periods = sorted({month(r[origin]) for r in rows})
    change_attribution = {
        "status": "UNAVAILABLE",
        "missing_inputs": ["two_comparable_booking_cohorts"],
    }
    if len(periods) >= 2 and top:
        first = [r for r in rows if month(r[origin]) == periods[0]]
        last = [r for r in rows if month(r[origin]) == periods[-1]]
        change_attribution = decompose_groups(
            engine,
            first,
            last,
            spec,
            plan,
            lambda row: tuple(matches(row, item["predicate"]) for item in top),
            "disjoint_top_segment_membership_symmetric_Kitagawa",
            request.min_n,
        )
        change_attribution.update(
            {
                "periods": [periods[0], periods[-1]],
                "comparison_mob": spec["horizon"],
                "segment_refs": [item["segment_ref"] for item in top],
                "alignment": "booking_cohorts_same_observed_MOB",
            }
        )
        for component in change_attribution.get("components", []):
            component["segments"] = [
                item["segment_ref"] for flag, item in zip(component["group"], top) if flag
            ]
    overlap["change_attribution_status"] = change_attribution["status"]
    return {
        "rows": result,
        "overlap": overlap,
        "change_attribution": change_attribution,
        "excluded_candidates": excluded,
        "source_exclusions": source_exclusions,
        "search_space": {
            "candidate_count": len(universe),
            "candidates": universe,
            "max_candidates": request.max_candidates,
        },
        "metric": mid,
        "metric_version": spec["version"],
        "min_sample_n": request.min_n,
        "mature_only": True,
        "multiple_testing_policy": request.multiple_test_policy,
        "statistical_assumptions": {
            "independent_loans": independent_loans,
            "bounded_loss_fraction_required": True,
            "bootstrap_intervals": "pointwise_not_post_selection",
        },
        "alpha": request.alpha,
        "comparator": "complement_within_product_booking_vintage_same_MOB; candidate_exposure_weights; reject_unmatched",
        "status": "EXPLORATORY"
        if request.multiple_test_policy == "exploratory_no_significance"
        else "OBSERVED",
        "warnings": [
            "Association is not causal evidence. Overlapping segment impacts must not be summed.",
            "Impact is excess bad exposure, not EL or excess bad loan count.",
        ],
    }


def default_predicates(engine, rows, plan=None, *, current_context=False):
    """Bounded explicit score bands; reuse accepted groups when supplied."""
    from .contracts import Group

    groups = (
        plan.groups
        if plan and (plan.groups or current_context)
        else [
            Group(field=engine.c.col("channel")),
            Group(
                field=engine.c.col("score"),
                kind="bands",
                bands=[
                    {"label": "low", "lower": 0, "upper": 500},
                    {"label": "500_550", "lower": 500, "upper": 550},
                    {"label": "550_700", "lower": 550, "upper": 700},
                    {"label": "high", "lower": 700, "upper": 1000},
                ],
            ),
        ]
    )
    choices = []
    for group in groups:
        values = {r.get(group.field) for r in rows if r.get(group.field) is not None}
        if group.kind == "category":
            options = [
                [{"field": group.field, "op": "eq", "value": v}] for v in sorted(values, key=str)
            ]
        elif group.kind == "bands":
            options = [
                [
                    f
                    for f in [
                        (
                            {"field": group.field, "op": "gte", "value": band.lower}
                            if band.lower is not None
                            else None
                        ),
                        (
                            {"field": group.field, "op": "lt", "value": band.upper}
                            if band.upper is not None
                            else None
                        ),
                    ]
                    if f
                ]
                for band in group.bands
            ]
        else:
            starts = sorted(
                {
                    math.floor((v - group.origin) / group.width) * group.width + group.origin
                    for v in values
                }
            )
            options = [
                [
                    {"field": group.field, "op": "gte", "value": lo},
                    {"field": group.field, "op": "lt", "value": lo + group.width},
                ]
                for lo in starts
            ]
        choices.append(options)
    if math.prod(len(x) for x in choices) > 100:
        raise ValueError("Слишком много групп: максимум 100")
    return [
        predicate
        for pair in product(*choices)
        for predicate in [[f for option in pair for f in option]]
        if any(matches(r, predicate) for r in rows)
    ]


def trend(engine, plan, request):
    mid, spec = metric_ref(engine, plan, request.metric)
    rows, excluded = population(engine, plan, spec)
    origin = engine.c.col("origination_date")
    dates = sorted({month(r[origin]) for r in rows})[-4:]
    results = []
    for predicate in default_predicates(engine, rows, plan, current_context=request.group_scope == "current_context"):
        points = []
        for dt in dates:
            members = [r for r in rows if matches(r, predicate) and month(r[origin]) == dt]
            e = engine.measure(members, spec, engine.coverage, plan)
            points.append(
                e | {"date": dt, "uncertainty": ratio_interval(atoms(engine, members, spec, plan))}
            )
        valid = len(points) == 4 and all(add_month(a, 1) == b for a, b in zip(dates, dates[1:]))
        valid &= all(p["sample"] >= request.min_n and p["status"] == "AVAILABLE" for p in points)
        values = [p["value"] for p in points]
        deltas = [
            b - a if a is not None and b is not None else None for a, b in zip(values, values[1:])
        ]
        flag = bool(
            valid
            and all(
                x is not None
                and x * (1 if spec.get("worse_direction", "increase") == "increase" else -1)
                > request.min_delta
                for x in deltas
            )
        )
        results.append(
            {
                "segment_ref": segment_name(predicate),
                "predicate": predicate,
                "dates": dates,
                "values": values,
                "deltas": deltas,
                "n_by_period": [p["sample"] for p in points],
                "points": points,
                "is_consecutive_deterioration": flag,
                "is_significant": None,
                "decomposition": decompose(
                    engine,
                    [r for r in rows if matches(r, predicate) and month(r[origin]) == dates[0]],
                    [r for r in rows if matches(r, predicate) and month(r[origin]) == dates[-1]],
                    spec,
                    plan,
                )
                if len(dates) >= 2
                else {"status": "UNAVAILABLE", "missing_inputs": ["two_comparable_cohorts"]},
                "status": "EXPLORATORY" if valid else "INSUFFICIENT_DATA",
            }
        )
    results.sort(key=lambda r: (not r["is_consecutive_deterioration"], r["segment_ref"]))
    portfolio_points = [
        engine.measure([r for r in rows if month(r[origin]) == dt], spec, engine.coverage, plan)
        | {"date": dt}
        for dt in dates
    ]
    return {
        "rows": results,
        "portfolio_points": portfolio_points,
        "metric": mid,
        "metric_version": spec["version"],
        "comparison_mob": spec["horizon"],
        "maturity_enforced": True,
        "source_exclusions": excluded,
        "warnings": ["Monotonic sign is descriptive, not significance or causality."],
    }


def early_warning(engine, plan, request):
    mid, spec = metric_ref(engine, plan, request.metric)
    if spec["horizon"] != request.current_mob:
        raise ValueError("Индикатор и current_mob должны совпадать")
    rows, excluded = population(engine, plan, spec)
    origin = engine.c.col("origination_date")
    product_key = engine.c.col("product")
    young = [r for r in rows if mob(r[origin], engine.coverage) < 4]
    cohorts = sorted({month(r[origin]) for r in young})[-3:]
    output = []
    for dt in cohorts:
        for predicate in default_predicates(engine, young, plan, current_context=request.group_scope == "current_context"):
            a = [r for r in young if month(r[origin]) == dt and matches(r, predicate)]
            products = {r[product_key] for r in a}
            b = [
                r
                for r in rows
                if month(r[origin]) < dt
                and mob(r[origin], engine.coverage) >= 4
                and matches(r, predicate)
                and r[product_key] in products
            ]
            if min(len(a), len(b)) < request.min_n:
                continue
            av = engine.measure(a, spec, engine.coverage, plan)
            bv = engine.measure(b, spec, engine.coverage, plan)
            output.append(
                {
                    "cohort": dt,
                    "predicate": predicate,
                    "segment_ref": segment_name(predicate),
                    "current_mob": request.current_mob,
                    "reference_mob": spec["horizon"],
                    "early_metric": av,
                    "metric": mid,
                    "reference": bv,
                    "sample_n": len(a),
                    "comparison_n": len(b),
                    "delta": av["value"] - bv["value"],
                    "flag": av["value"] - bv["value"] > request.min_effect,
                    "uncertainty": ratio_interval(atoms(engine, a, spec, plan)),
                    "npl30_4mob": {"value": None, "status": "IMMATURE_COHORT"},
                }
            )
    output.sort(key=lambda r: (not r["flag"], -r["delta"], r["segment_ref"]))
    return {
        "rows": output,
        "metric": mid,
        "metric_version": spec["version"],
        "forecast_status": "unavailable",
        "missing_inputs": ["validated_early_to_MOB4_prediction_model"],
        "source_exclusions": excluded,
        "warnings": [
            "FD is observed at MOB1; it is not the catalog FPD=NPL90@4. No future NPL has been imputed."
        ],
    }


def decompose(engine, first, last, spec, plan):
    def key(row):
        score = row.get(engine.c.col("score"))
        return (
            None if score is None else math.floor(score / 50) * 50,
            row.get(engine.c.col("new_repeat")),
        )

    decomposition = decompose_groups(
        engine, first, last, spec, plan, key, "symmetric_Kitagawa_fixed_score_50_new_repeat"
    )
    score_field, type_field = engine.c.col("score"), engine.c.col("new_repeat")
    for component in decomposition.get("components", []):
        score, customer_type = component["group"]
        bounds = [{"field": score_field, "op": "is_null", "value": None}] if score is None else [
            {"field": score_field, "op": "gte", "value": score},
            {"field": score_field, "op": "lt", "value": score + 50},
        ]
        component["predicate"] = bounds + [
            {"field": type_field, "op": "is_null" if customer_type is None else "eq",
             "value": customer_type},
        ]
    return decomposition


def partners(engine, plan, request):
    mid, spec = metric_ref(engine, plan, request.metric)
    rows, excluded = population(engine, plan, spec)
    partner = engine.c.col("partner_id")
    origin = engine.c.col("origination_date")
    if not any(r.get(partner) for r in rows):
        return {
            "status": "UNAVAILABLE",
            "rows": [],
            "missing_inputs": ["verified_partner_id"],
            "metric": mid,
        }
    dates = sorted({month(r[origin]) for r in rows})
    apps = engine._rows("applications")
    c = engine.c
    result = []
    for pid in sorted({r.get(partner) for r in rows if r.get(partner)}):
        members = [r for r in rows if r.get(partner) == pid]
        if len(members) < request.min_n:
            continue
        a = [r for r in members if month(r[origin]) == dates[0]]
        b = [r for r in members if month(r[origin]) == dates[-1]]
        ea = engine.measure(a, spec, engine.coverage, plan)
        eb = engine.measure(b, spec, engine.coverage, plan)
        # Application filter/period scope is applied at application grain, not inferred from funded loans.
        app_members = [
            r
            for r in apps
            if r.get(c.col("partner_id", "applications")) == pid
            and all(condition_matches(r.get(f.field), f.op, f.value) for f in plan.filters)
            and (
                not plan.period_from
                or month(r[c.col("application_date", "applications")]) >= month(plan.period_from)
            )
            and (
                not plan.period_to
                or month(r[c.col("application_date", "applications")]) <= month(plan.period_to)
            )
        ]
        approvals = sum(r[c.col("decision", "applications")] in (1, 2) for r in app_members)
        result.append(
            {
                "partner_id": pid,
                "applications": len(app_members),
                "approvals": approvals,
                "approval_rate": approvals / len(app_members) if app_members else None,
                "application_periods": sorted({month(r[c.col("application_date", "applications")]) for r in app_members}),
                "loans": len(members),
                "risk": engine.measure(members, spec, engine.coverage, plan),
                "periods": [dates[0], dates[-1]],
                "risk_delta": eb["value"] - ea["value"] if a and b else None,
                "volume_delta": len(b) - len(a),
                "volume_start": len(a),
                "volume_end": len(b),
                "risk_start": ea,
                "risk_end": eb,
                "growing_and_worsening": bool(
                    len(b) > len(a) and a and b and eb["value"] > ea["value"]
                ),
                "volume_scope": "same_mature_booking_cohorts_as_risk_comparison",
                "decomposition": decompose(engine, a, b, spec, plan),
                "economic_status": "UNAVAILABLE",
                "missing_inputs": [
                    "funding_curve",
                    "cashflow_forecasts",
                    "cost_allocation",
                    "validated_PD_LGD_EAD",
                ],
                "predicate": [{"field": partner, "op": "eq", "value": pid}],
            }
        )
    result.sort(key=lambda r: (-(r["risk_delta"] or 0), r["partner_id"]))
    return {
        "rows": result,
        "metric": mid,
        "metric_version": spec["version"],
        "maturity_enforced": True,
        "source_exclusions": excluded,
        "warnings": ["Mix and within are descriptive; no causal policy effect is established."],
    }
