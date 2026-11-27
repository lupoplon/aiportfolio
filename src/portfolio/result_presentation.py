"""Human-readable labels from already calculated analytical results."""

_MONTHS = ("январь", "февраль", "март", "апрель", "май", "июнь",
           "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь")


def month_label(date):
    return f"{_MONTHS[int(date[5:7]) - 1]} {date[:4]}"


def number(value):
    return f"{value:,.2f}".rstrip("0").rstrip(".").replace(",", " ").replace(".", ",")


def metric_value(value, unit):
    if value is None:
        return "нет данных"
    if unit == "ratio":
        return number(value * 100) + "%"
    return number(value) + (" ₽" if unit == "RUB" else "")


def analysis_message(analysis, previous, catalog):
    rows = analysis["rows"]
    if not rows:
        return "В выбранном отборе нет наблюдений."
    plan = analysis["plan"]
    latest = max(row["period"] for row in rows)
    row = next(row for row in rows if row["period"] == latest)
    parts = []
    for metric in plan["metrics"][:3]:
        evidence = row["_evidence"][metric]
        spec = catalog.metrics[metric]
        value = metric_value(evidence["value"], spec["unit"])
        base_label = "заявок" if spec["family"] == "application" else "договоров"
        base = f"{number(evidence['sample'])} {base_label}"
        if spec.get("op") == "approval_ratio" and evidence["denominator"]:
            base = f"{number(evidence['numerator'])} из {number(evidence['denominator'])} заявок"
        parts.append(f"{catalog.metric_title(metric)} — {value} ({base})")
    group = " × ".join(str(row[g["field"]]) for g in plan["groups"])
    lead = month_label(latest)
    if plan["view"] == "segments":
        dates = analysis.get("observed_period") or []
        lead = "Итог по отбору" + (" · " + " — ".join(map(month_label, dict.fromkeys(dates))) if dates else "")
    count = sum(item["period"] == latest for item in rows)
    scope = f"{lead} · {group}" if group else lead
    if count > 1:
        scope += f" (первая группа из {count})"
    message = f"{scope}. " + ". ".join(parts) + "." if parts else f"{scope}. Результат в таблице."
    changes = []
    for condition in plan["filters"]:
        if condition not in previous["filters"]:
            field = condition["field"]
            table = "applications" if field == catalog.col("decision", "applications") else "loans"
            title = catalog.field(field, table)[1].get("title", field)
            op = {"eq": "=", "ne": "≠", "lt": "<", "lte": "≤", "gt": ">", "gte": "≥"}.get(
                condition["op"], condition["op"]
            )
            value = condition["value"]
            changes.append(f"{title} {op}" + (f" {value}" if value is not None else ""))
    if changes:
        message += " Добавлен отбор · " + ", ".join(changes) + "."
    missing = (analysis.get("application_period") or {}).get("missing_months", [])
    if missing:
        message += " В отборе нет заявок за " + ", ".join(map(month_label, missing[:6]))
        message += "." if len(missing) <= 6 else f" и ещё за {len(missing) - 6} мес."
    return message


def segment_message(row, unit):
    if "benchmark" in row:
        amount = " ₽" if unit == "ratio" and row.get("impact_unit") == "RUB" else ""
        return (
            f"{number(row['numerator'])}{amount} / {number(row['denominator'])}{amount}. "
            f"Ориентир {metric_value(row['benchmark'], unit)}, "
            f"база сравнения {number(row['comparison_n'])} договоров."
        )
    if row.get("dates"):
        points = [
            f"{month_label(date)} · {metric_value(value, unit)} · n={sample}"
            for date, value, sample in zip(row["dates"], row["values"], row["n_by_period"])
        ]
        return " / ".join(points) + "."
    return "Открыт сохранённый результат."
