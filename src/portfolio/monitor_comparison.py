"""Dated comparisons for saved analytical views; no change without new evidence."""

from .identity import canonical


def compare_saved_view(definition, evaluation, name=None):
    baseline = definition.get("baseline")
    data = evaluation.get("analysis")
    result = {"status": "NOT_EVALUATED", "rows": [], "message": "Мониторинг ещё не пересчитан."}
    if not baseline or not data:
        return result
    result.update(
        before_as_of=baseline["coverage"],
        after_as_of=data["coverage"],
        before_snapshot_id=baseline.get("snapshot_id"),
        after_snapshot_id=data.get("snapshot_id"),
    )
    if (
        data["revision"] <= baseline["revision"]
        or baseline.get("snapshot_id") == data.get("snapshot_id")
        and baseline.get("snapshot_id")
    ):
        return result | {
            "status": "WAITING_FOR_NEW_DATA",
            "message": "Ожидаются новые данные после постановки на мониторинг.",
        }
    before_period = baseline.get("period")
    after_period = max((r["period"] for r in data["rows"]), default=None)
    if not before_period or not after_period or after_period < before_period:
        return result | {
            "status": "NO_COMPARABLE_DATA",
            "message": "Нет сопоставимых новых наблюдений.",
        }
    groups = definition["plan"]["groups"]

    def key(row):
        return canonical([row.get(g["field"]) for g in groups])

    current = {key(r): r for r in data["rows"] if r["period"] == after_period}
    rows = []
    for old in baseline["rows"]:
        now = current.get(key(old))
        if now is None:
            continue
        for metric, version in baseline["metric_versions"].items():
            if version != definition["metric_versions"].get(metric):
                continue
            a, b = (
                old.get("_evidence", {}).get(metric, {}),
                now.get("_evidence", {}).get(metric, {}),
            )
            if a.get("status") != "AVAILABLE" or b.get("status") != "AVAILABLE":
                continue
            if old.get(metric) is None or now.get(metric) is None:
                continue
            if before_period == after_period and old[metric] == now[metric]:
                continue
            rows.append(
                {
                    "segment": " × ".join(str(old.get(g["field"], "Unknown")) for g in groups)
                    or ((name or "Текущий отбор") if definition["plan"].get("filters") else "Весь портфель"),
                    "metric": metric,
                    "before": old[metric],
                    "after": now[metric],
                    "delta": now[metric] - old[metric],
                    "before_period": before_period,
                    "after_period": after_period,
                }
            )
    if not rows:
        return result | {
            "status": "NO_NEW_OBSERVATIONS",
            "message": "Новых сопоставимых значений нет; изменения не показаны.",
        }
    correction = before_period == after_period
    return result | {
        "status": "CORRECTION" if correction else "NEW_PERIOD",
        "message": "Исправление данных за тот же период, не месячная динамика."
        if correction
        else "Сравнение с датой постановки на мониторинг.",
        "rows": rows,
    }
