"""Bounded weighted decision tree over observed MOB4 account outcomes."""

from .data import add_month, mob, month
from .engine import condition_matches
from .research_views import wilson


def risk_tree(engine, plan, request):
    target = "npl30_4mob_account_rate"
    plan = plan.model_copy(update={"view": "vintage", "metrics": [target], "rank_metric": None})
    engine.validate(plan)
    engine._load()
    catalog = engine.c
    origin = catalog.col("origination_date")
    principal = catalog.col("original_principal_amount")
    days = catalog.col("days_past_due", "monthly")
    status = catalog.col("status", "monthly")
    records = []
    for loan in engine.selected(plan):
        vintage = month(loan[origin])
        if (plan.period_from and vintage < month(plan.period_from)
                or plan.period_to and vintage > month(plan.period_to)
                or mob(loan[origin], engine.coverage) < 4):
            continue
        observation = engine._observation(loan, add_month(loan[origin], 4))
        if observation is None or observation[days] is None:
            return {"rows": [], "reason": "В отборе есть вызревшие кредиты без среза на MOB4. Уточните отбор."}
        bad = observation[status] == catalog.data["active_status"] and observation[days] >= 30
        records.append((loan, float(loan[principal]), bad))
    if not records:
        return {"rows": [], "reason": "Нет вызревших наблюдений на MOB4"}
    fields = [field for field in catalog.dimensions()
              if field != origin and catalog.field(field)[1].get("present") is not False][:40]

    def summary(rows):
        weight = sum(r[1] for r in rows)
        bad_weight = sum(r[1] for r in rows if r[2])
        square_weight = sum(r[1] ** 2 for r in rows)
        effective = weight ** 2 / square_weight if square_weight else 0
        share = bad_weight / weight if weight else 0
        return weight, weight * share * (1 - share), effective

    def candidates(field, rows):
        values = [r[0].get(field) for r in rows]
        known = sorted({value for value in values if value is not None})
        if None in values and known:
            yield ("is_null", "not_null", None)
        if None in values or len(known) < 2:
            return
        if catalog.field(field)[1]["type"] in {"REAL", "MONEY", "INTEGER"}:
            for index in sorted({len(known) * step // 10 for step in range(1, 10)} - {0}):
                yield ("lt", "gte", known[index])
        elif len(known) <= 30:
            for value in known:
                yield ("eq", "ne", value)

    def build(rows, path, depth):
        weight, impurity, effective = summary(rows)
        count = len(rows)
        bad = sum(r[2] for r in rows)
        value = bad / count
        result = {
            "conditions": path, "sample": count, "bad": bad, "issued": weight,
            "value": value, "effective_sample": effective,
            "interval": wilson(bad, count), "children": [],
        }
        if path and catalog.field(path[-1]["field"])[1]["type"] == "TEXT":
            field = path[-1]["field"]
            values = sorted({str(r[0][field]) for r in rows if r[0].get(field) is not None})
            result["composition"] = {"field": field, "values": values[:5], "count": len(values),
                                     "has_missing": any(r[0].get(field) is None for r in rows)}
        if depth >= request.depth or count < request.min_leaf * 2 or impurity <= 0:
            return result
        best_gain = 1e-8
        best = None
        for field in fields:
            for positive, negative, value in candidates(field, rows):
                left, right = [], []
                for row in rows:
                    side = left if condition_matches(row[0].get(field), positive, value) else right
                    side.append(row)
                if min(len(left), len(right)) < request.min_leaf:
                    continue
                left_summary, right_summary = summary(left), summary(right)
                gain = impurity - left_summary[1] - right_summary[1]
                if gain > best_gain:
                    best_gain = gain
                    best = ((left, positive), (right, negative), field, value)
        if best:
            left, right, field, value = best
            result["children"] = [
                build(rows, [*path, {"field": field, "op": op, "value": value}], depth + 1)
                for rows, op in (left, right)
            ]
        return result

    tree = build(records, [], 0)
    return {"tree": tree, "rows": [], "metric": target, "coverage": engine.coverage}
