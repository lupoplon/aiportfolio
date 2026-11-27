"""Presentation-neutral summaries for attribute and pair exploration."""

from itertools import combinations
from math import log, sqrt


def wilson(successes, count):
    z = 1.959963984540054
    rate = successes / count
    scale = 1 + z * z / count
    center = (rate + z * z / (2 * count)) / scale
    radius = z * sqrt(rate * (1 - rate) / count + z * z / (4 * count ** 2)) / scale
    return [max(0, center - radius), min(1, center + radius)]


def group_result(engine, plan, *, with_reference=True, with_details=True, enforce_row_limit=True):
    if len(plan.metrics) != 1 or not 1 <= len(plan.groups) <= 2 or plan.statistics:
        raise ValueError("Выберите одну метрику и один или два признака")
    view = "calendar" if plan.view == "calendar" else "segments"
    grouped = plan.model_copy(update={
        "view": view, "top_n": None, "rank_metric": None,
        "rank_date": None, "contribution": False,
    })
    data = engine.run(grouped, group_table=True, research_details=with_details,
                      enforce_row_limit=enforce_row_limit)
    metric = grouped.metrics[0]
    if with_reference:
        baseline = engine.run(grouped.model_copy(update={"groups": []}), group_table=True)
        data["reference"] = next((row["_evidence"][metric] for row in baseline["rows"]), None)
    if with_details and engine.c.metrics[metric]["op"] == "account_ratio":
        bins = []
        for row in data["rows"]:
            evidence = row["_evidence"][metric]
            if evidence["status"] == "AVAILABLE" and evidence["denominator"] > 0:
                evidence["interval"] = wilson(evidence["numerator"], evidence["denominator"])
                bins.append((evidence["numerator"], evidence["denominator"] - evidence["numerator"]))
        if len(grouped.groups) == 1 and len(bins) == len(data["rows"]) and len(bins) > 1:
            bad_total = sum(bad for bad, _ in bins)
            good_total = sum(good for _, good in bins)
            if bad_total and good_total:
                bad_rate = [(bad + 0.5) / (bad_total + 0.5 * len(bins)) for bad, _ in bins]
                good_rate = [(good + 0.5) / (good_total + 0.5 * len(bins)) for _, good in bins]
                data["information_value"] = sum((bad - good) * log(bad / good)
                                                for bad, good in zip(bad_rate, good_rate))
                for row, bad, good in zip(data["rows"], bad_rate, good_rate):
                    row["_evidence"][metric]["woe"] = log(good / bad)
    return data


def attribute_cards(engine, plan, request, max_rows):
    limit = min(request.page_size, max_rows // len(request.features))
    if not limit:
        raise ValueError("Слишком много признаков для заданного лимита строк")
    cards = []
    reference = None
    for group in request.features:
        grouped = plan.model_copy(update={"groups": [group], "statistics": []})
        result = group_result(engine, grouped, with_reference=not cards, enforce_row_limit=False)
        reference = result.setdefault("reference", reference)
        rows = result["rows"]
        result["total_groups"] = len(rows)
        result["page_size"] = limit
        result["offset"] = request.offset
        result["rows"] = sorted(rows, key=lambda row: -row["_sample"])[request.offset:request.offset + limit]
        cards.append({"field": group.field, "data": result})
    return {"cards": cards}


def rank_pairs(engine, plan, request):
    if len(plan.metrics) != 1:
        raise ValueError("Для рейтинга выберите одну метрику")
    metric = plan.metrics[0]
    spec = engine.c.metrics[metric]
    direction = spec.get("worse_direction")
    if direction not in {"increase", "decrease"}:
        raise ValueError("Для этой метрики не задано направление ухудшения")
    rows = []
    reference = None
    for first, second in combinations(request.features, 2):
        grouped = plan.model_copy(update={"groups": [first, second], "statistics": []})
        result = group_result(engine, grouped, with_reference=reference is None, with_details=False)
        if reference is None:
            reference = (result["reference"] or {}).get("value")
            if reference is None:
                break
        eligible = [
            row for row in result["rows"]
            if row["_evidence"][metric]["status"] == "AVAILABLE"
            and row["_evidence"][metric]["sample"] >= request.min_n
        ]
        if not eligible:
            continue
        sign = 1 if direction == "increase" else -1
        def impact(row):
            effect = sign * (row[metric] - reference)
            base = row["_evidence"][metric].get("denominator")
            return effect * base if spec["op"] in {"ratio", "account_ratio"} and base else effect

        worst = max(eligible, key=impact)
        effect = sign * (worst[metric] - reference)
        if effect <= 0:
            continue
        evidence = worst["_evidence"][metric]
        rows.append({
            "fields": [first.field, second.field], "value": worst[metric],
            "sample": evidence["sample"], "numerator": evidence["numerator"],
            "reference": reference, "adverse_delta": effect, "rank_score": impact(worst),
            "worst_values": [worst[first.field], worst[second.field]],
            "excess_count": (impact(worst) if spec["op"] == "account_ratio" else None),
            "excess_amount": (max(0, effect) * evidence["denominator"]
                              if spec["op"] == "ratio" and evidence.get("denominator") else None),
        })
    return {"rows": sorted(rows, key=lambda row: -row["rank_score"]), "metric": metric}
