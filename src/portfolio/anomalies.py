"""Numerical checks are independent of the language model."""

from __future__ import annotations

from collections import defaultdict

from .contracts import Plan, Rule
from .data import add_month


def evaluate(engine, plan: Plan, rule: Rule, ci_method: str = "") -> dict:
    if plan.view == "segments" and rule.op not in {"gt", "gte", "lt", "lte"}:
        raise ValueError("Для проверки динамики переключитесь на винтажи или календарную динамику")
    if rule.metric not in plan.metrics:
        raise ValueError("Добавьте проверяемую метрику в текущий анализ")
    if (
        rule.op not in {"consecutive_increase", "consecutive_decrease", "ci_mean"}
        and rule.threshold is None
    ):
        raise ValueError("Для пороговой проверки нужен порог")
    if rule.op == "ci_mean" and ci_method != "student_t_95":
        raise ValueError("Метод 95%-го интервала ещё не согласован: выберите другое правило")
    # Need historical points outside the displayed window, not a fabricated short baseline.
    analysis = plan.model_copy(deep=True)
    analysis.top_n, analysis.min_sample = None, 0
    if plan.view != "segments":
        analysis.period_from = None
    if plan.view != "segments":
        analysis.mature_only = False
    data = engine.run(analysis)
    series = defaultdict(dict)
    for row in data["rows"]:
        key = tuple(row[g.field] for g in plan.groups)
        series[key][row["period"]] = row
    dates = sorted({r["period"] for r in data["rows"]})
    if not dates:
        return {"rows": [], "rule": rule.model_dump(), "reason": "NO_OBSERVATIONS"}
    target = dates[-1]
    output = []
    for at in dates if rule.op == "ci_mean" or rule.scope == "period" else [target]:
        for key, points in sorted(series.items()):
            count = (
                rule.months + 1
                if rule.op == "ci_mean"
                else (
                    rule.steps + 1
                    if rule.op.startswith("consecutive")
                    or "increase_gt" in rule.op
                    or "decrease_gt" in rule.op
                    else 2
                    if rule.op.startswith("crosses_")
                    else 1
                )
            )
            needed = [add_month(at, -i) for i in reversed(range(count))]
            selected = [points.get(at) for at in needed]
            evidence = [r["_evidence"][rule.metric] if r else None for r in selected]
            valid = all(
                e
                and e["status"] == "AVAILABLE"
                and e["value"] is not None
                and e["sample"] >= rule.min_sample
                for e in evidence
            )
            entry = {
                "groups": dict(zip([g.field for g in plan.groups], key)),
                "date": at,
                "status": "INSUFFICIENT_DATA",
                "flag": None,
                "window": needed,
                "values": [e["value"] if e else None for e in evidence],
                "samples": [e["sample"] if e else None for e in evidence],
            }
            if valid:
                values = entry["values"]
                if rule.op == "gt":
                    flag = values[-1] > rule.threshold
                elif rule.op == "lt":
                    flag = values[-1] < rule.threshold
                elif rule.op == "gte":
                    flag = values[-1] >= rule.threshold
                elif rule.op == "lte":
                    flag = values[-1] <= rule.threshold
                elif rule.op == "crosses_above":
                    flag = values[-2] <= rule.threshold < values[-1]
                elif rule.op == "crosses_below":
                    flag = values[-2] >= rule.threshold > values[-1]
                elif "increase_gt" in rule.op or "decrease_gt" in rule.op:
                    change = values[-1] - values[0]
                    if rule.op.startswith("relative"):
                        if values[0] <= 0:
                            output.append(entry)
                            continue
                        change /= values[0]
                    if "decrease_gt" in rule.op:
                        change = -change
                    entry["change"] = change
                    flag = change > rule.threshold
                elif rule.op.startswith("consecutive"):
                    flag = all(
                        b > a if rule.op == "consecutive_increase" else b < a
                        for a, b in zip(values, values[1:])
                    )
                else:
                    import statistics

                    from scipy.stats import t

                    history = values[:-1]
                    mean = statistics.mean(history)
                    upper = mean + float(t.ppf(0.975, 11)) * statistics.stdev(history) / (12**0.5)
                    entry.update(
                        mean=mean, lower=2 * mean - upper, upper=upper, method="student_t_95"
                    )
                    flag = values[-1] > upper
                entry.update(status="BREACHED" if flag else "OK", flag=flag)
            output.append(entry)
    report = {
        "rows": [
            row
            for row in output
            if (
                rule.scope == "period" and (not plan.period_from or row["date"] >= plan.period_from)
            )
            or (rule.scope == "latest" and row["date"] == target)
        ],
        "chart": output if rule.op == "ci_mean" else [],
        "rule": rule.model_dump(),
        "target": target,
        "coverage": data["coverage"],
        "revision": data["revision"],
    }

    if rule.scope == "period":
        displayed = engine.run(plan)
        matches = {
            (r["date"], tuple(r["groups"].get(g.field) for g in plan.groups))
            for r in report["rows"]
            if r["flag"] is True
        }
        groups = {key for _, key in matches}
        report["analysis"] = displayed | {
            "rows": [
                r
                for r in displayed["rows"]
                if (r["period"], tuple(r[g.field] for g in plan.groups)) in matches
            ]
        }
        report["chart_analysis"] = displayed | {
            "rows": [
                r for r in displayed["rows"] if tuple(r[g.field] for g in plan.groups) in groups
            ]
        }
    return report
