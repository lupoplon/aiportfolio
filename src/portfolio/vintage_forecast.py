"""Versioned MOB1 estimator for the account NPL30+ rate at MOB4."""

import argparse
import json
import os
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from .data import add_month, mob
from .identity import digest

ACTUAL = "npl30_4mob_account_rate"
FORECAST = "npl30_4mob_account_forecast"


def outcome(engine, loan, age, threshold):
    catalog = engine.c
    origin = loan[catalog.col("origination_date")]
    if mob(origin, engine.coverage) < age:
        return None
    row = engine._observation(loan, add_month(origin, age))
    days = catalog.col("days_past_due", "monthly")
    if row is None or row[days] is None:
        return None
    return int(row[catalog.col("status", "monthly")] == catalog.data["active_status"]
               and row[days] >= threshold)


def train(engine, snapshot):
    engine._load()
    origin = engine.c.col("origination_date")
    product = engine.c.col("product")
    channel = engine.c.col("channel")
    cohorts = {}
    eligible = Counter()
    checked = defaultdict(list)
    products_by_vintage = {}
    for loan in engine.loans:
        if mob(loan[origin], engine.coverage) < 4:
            continue
        vintage = add_month(loan[origin], 0)
        scopes = [(vintage, "vintage", ""), (vintage, "product", str(loan[product])),
                  (vintage, "channel", str(loan.get(channel) or "Не заполнено"))]
        feature, label = outcome(engine, loan, 1, 1), outcome(engine, loan, 4, 30)
        for scope in scopes:
            eligible[scope] += 1
            if feature is not None and label is not None:
                checked[scope].append((feature, label))
        if feature is not None and label is not None:
            products_by_vintage.setdefault(vintage, set()).add(loan[product])
            cohorts.setdefault(vintage, []).append((feature, label))
    vintages = sorted(cohorts)
    if len(vintages) < 4:
        raise ValueError("Для проверки модели нужны минимум четыре вызревших винтажа")
    split = len(vintages) - max(1, len(vintages) // 4)
    validation_as_of = add_month(vintages[split], 1)
    fitting_vintages = [v for v in vintages[:split] if add_month(v, 4) <= validation_as_of]
    products = set().union(*(products_by_vintage[v] for v in fitting_vintages))
    checked_products = set().union(*(products_by_vintage[v] for v in vintages[split:]))
    if checked_products != products:
        raise ValueError("Для каждого продукта нужна обучающая и отложенная история")
    sample = [item for v in fitting_vintages for item in cohorts[v]]
    validation = [item for v in vintages[split:] for item in cohorts[v]]
    fitted = [[y for x, y in sample if x == factor] for factor in (0, 1)]
    if len(validation) < 100 or min(map(len, fitted)) < 30 or len({y for _, y in sample}) < 2:
        raise ValueError("Недостаточно известных исходов для обучения и проверки модели")
    probabilities = [(sum(labels) + 1) / (len(labels) + 2) for labels in fitted]
    baseline = sum(y for _, y in sample) / len(sample)
    brier = sum((probabilities[x] - y) ** 2 for x, y in validation) / len(validation)
    baseline_brier = sum((baseline - y) ** 2 for _, y in validation) / len(validation)
    calibration = abs(sum(probabilities[x] - y for x, y in validation) / len(validation))
    if brier > baseline_brier or calibration > 0.05:
        raise ValueError("Прогноз не прошёл проверку на отложенных винтажах")
    validation_rows = []
    minimum = 50
    for (vintage, field, group), population in sorted(eligible.items()):
        if vintage < vintages[split]:
            continue
        pairs = checked[vintage, field, group]
        n = len(pairs)
        row = {"vintage": vintage, "field": field, "group": group,
               "eligible": population, "sample": n, "coverage": n / population,
               "status": "INSUFFICIENT_DATA", "actual": None, "forecast": None, "error": None}
        if n >= minimum:
            actual = sum(y for _, y in pairs) / n
            forecast = sum(probabilities[x] for x, _ in pairs) / n
            row.update(status="AVAILABLE", actual=actual, forecast=forecast,
                       error=actual - forecast)
        validation_rows.append(row)
    payload = {
        "method": "mob1_dpd_observed_rate_v1",
        "validation_report": {"fit_as_of": validation_as_of, "min_sample": minimum,
                              "mode": "event_time_on_one_snapshot",
                              "status": "AVAILABLE" if len(vintages[split:]) >= 2 else "ONE_HOLDOUT_VINTAGE",
                              "rows": validation_rows},
        "metric_version": engine.c.metrics[ACTUAL]["version"], "snapshot_id": snapshot,
        "coverage": engine.repo.metadata()["coverage"], "probabilities": probabilities, "products": sorted(products),
        "train_through": fitting_vintages[-1], "validation_from": vintages[split],
        "validation_sample": len(validation), "brier": brier,
        "baseline_brier": baseline_brier, "calibration_gap": calibration,
    }
    return payload | {"version": digest(payload)}


def load_model(required_version=None, as_of=None):
    filename = os.getenv("PORTFOLIO_FORECAST_MODEL")
    if not filename:
        return None
    path = Path(filename)
    if path.is_dir():
        candidates = [path / (required_version + ".json")] if required_version else sorted(path.glob("*.json"))
    else:
        candidates = [path.with_name(required_version + ".json"), path] if required_version else [path]
    models = []
    for candidate in dict.fromkeys(candidates):
        try:
            payload = json.loads(candidate.read_text(encoding="utf-8"))
            version = payload.pop("version")
            if (version != digest(payload) or payload["method"] != "mob1_dpd_observed_rate_v1"
                    or required_version and version != required_version):
                continue
            date.fromisoformat(payload["coverage"])
            if as_of and payload["coverage"] > as_of:
                continue
            if not all(isinstance(payload[key], str) and payload[key]
                       for key in ("snapshot_id", "metric_version")):
                continue
            probabilities = payload["probabilities"]
            products = payload["products"]
            if (len(probabilities) == 2 and all(0 <= value <= 1 for value in probabilities)
                    and isinstance(products, list) and products
                    and all(isinstance(product, str) for product in products)):
                models.append(payload | {"version": version})
        except (OSError, TypeError, ValueError, KeyError, AttributeError):
            continue
    return max(models, key=lambda model: (model["coverage"], model["version"]), default=None)


def measure(engine, loans, model):
    origin = engine.c.col("origination_date")
    eligible = [loan for loan in loans if 1 <= mob(loan[origin], engine.coverage) < 4]
    evidence = {"value": None, "sample": 0, "eligible_count": len(eligible),
                "coverage": engine.repo.metadata()["coverage"], "target_mob": 4, "feature_mob": 1}
    if not eligible:
        return evidence | {"status": "FORECAST_NOT_APPLICABLE"}
    if (not model or model["coverage"] > evidence["coverage"]
            or model["metric_version"] != engine.c.metrics[ACTUAL]["version"]):
        return evidence | {"status": "FORECAST_MODEL_UNAVAILABLE"}
    product = engine.c.col("product")
    if any(loan[product] not in model["products"] for loan in eligible):
        return evidence | {"status": "FORECAST_OUTSIDE_MODEL_SCOPE"}
    features = [outcome(engine, loan, 1, 1) for loan in eligible]
    probabilities = [model["probabilities"][x] for x in features if x is not None]
    count = len(probabilities)
    evidence |= {"sample": count, "model_version": model["version"],
                 "model_snapshot": model["snapshot_id"], "forecast_coverage": count / len(eligible)}
    if count < 30 or count != len(eligible) or len(eligible) != len(loans):
        return evidence | {"status": "FORECAST_INSUFFICIENT_DATA"}
    total = sum(probabilities)
    return evidence | {"status": "FORECAST", "value": total / count, "numerator": total,
                       "basis_id": basis_id(engine, eligible),
                       "actual_metric_version": model["metric_version"],
                       "denominator": count, "component": total}


def main():
    import sqlite3
    from tempfile import TemporaryDirectory

    from .archive import Archive
    from .config import Catalog
    from .data import Repository

    parser = argparse.ArgumentParser(description="Обучение модели NPL на опубликованном снимке")
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--snapshot")
    args = parser.parse_args()
    if not args.database.is_file():
        parser.error("База опубликованных снимков не найдена")
    try:
        with TemporaryDirectory(prefix="portfolio-forecast-") as temporary:
            copy = Path(temporary) / "portfolio.sqlite"
            with sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True) as source:
                with sqlite3.connect(copy) as backup:
                    source.backup(backup)
            archive = Archive(Repository(copy, Catalog()))
            snapshot = args.snapshot or archive.latest()
            if not snapshot:
                raise ValueError("Опубликуйте снимок перед обучением")
            model = train(archive.engine(snapshot), snapshot)
        args.output.mkdir(parents=True, exist_ok=True)
        with (args.output / (model["version"] + ".json")).open("x", encoding="utf-8") as output:
            json.dump(model, output, ensure_ascii=False, indent=2, allow_nan=False)
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.error(str(error))
    print(model["version"])




def basis_id(engine, loans):
    identifier = engine.c.col("loan_id")
    return digest(sorted(loan[identifier] for loan in loans))


def signals(engine, plan, request):
    from .contracts import Plan

    target = plan.model_copy(update={"view": "vintage", "metrics": [FORECAST, ACTUAL],
                                     "mature_only": False, "top_n": None, "rank_date": None,
                                     "rank_metric": None, "contribution": False, "statistics": []})
    result = engine.run(target, group_table=True)
    rule = {"threshold": request.threshold, "min_n": request.min_n, "metric": FORECAST}
    rule_id = digest(rule)
    rows = []
    for row in result["rows"]:
        prediction = row["_evidence"][FORECAST]
        if prediction["status"] == "FORECAST_NOT_APPLICABLE":
            continue
        forecast = prediction["value"]
        period = row["period"]
        drill_plan = Plan.model_validate(target.model_dump() | {
            "period_from": period, "period_to": period,
            "forecast_model_version": prediction.get("model_version"),
            "filters": [*target.model_dump()["filters"], *row["_conditions"]],
        })
        rows.append({
            "period": period, "segment": " × ".join(str(row[group.field]) for group in target.groups),
            "forecast": forecast, "threshold": request.threshold,
            "delta": None if forecast is None else forecast - request.threshold,
            "sample": prediction["sample"],
            "status": prediction["status"] if forecast is None else
                      "INSUFFICIENT_SAMPLE" if prediction["sample"] < request.min_n else
                      "BREACHED" if forecast > request.threshold else "OK",
            "prediction": prediction, "open_plan": drill_plan.model_dump(), "rule_id": rule_id,
        })
    return {"rows": rows, "metric": FORECAST, "rule": rule | {"version": rule_id}}


def compare(app, engine, snapshot, request):
    from .contracts import Plan

    saved = app.archive.artifact(request.analysis_id)
    if saved["provenance"]["plan"].get("request", {}).get("kind") != "forecast_signals":
        raise ValueError("Выберите сохранённый прогноз из раннего риска")
    if request.row >= len(saved["rows"]):
        raise ValueError("Строка прогноза не найдена")
    row = saved["rows"][request.row]
    source = row["prediction"]
    if source["value"] is None:
        raise ValueError("В выбранной строке прогноза нет")
    target = Plan.model_validate(row["open_plan"]).model_copy(update={
        "snapshot_id": snapshot, "metrics": [ACTUAL], "mature_only": False,
        "groups": [], "top_n": None, "rank_metric": None,
    })
    try:
        actuals = engine.run(target)
    except ValueError:
        return {"rows": [{
            "period": row["period"], "segment": row["segment"], "forecast": source["value"],
            "forecast_as_of": saved["as_of"], "actual": None, "actual_as_of": snapshot,
            "difference": None, "status": "ACTUAL_SCOPE_UNAVAILABLE",
        }], "metric": ACTUAL, "source_analysis_id": request.analysis_id}
    loans = [loan for loan in engine.selected(target)
             if add_month(loan[engine.c.col("origination_date")], 0) == row["period"]]
    actual = actuals["rows"][0]["_evidence"][ACTUAL] if actuals["rows"] else {}
    status = "AVAILABLE"
    if engine.c.metrics[ACTUAL]["version"] != source["actual_metric_version"]:
        status = "ACTUAL_DEFINITION_CHANGED"
    elif not actuals["rows"] or basis_id(engine, loans) != source["basis_id"]:
        status = "ACTUAL_BASIS_CHANGED"
    elif actual.get("status") == "PRELIMINARY":
        status = "ACTUAL_IMMATURE"
    elif actual.get("status") != "AVAILABLE":
        status = "ACTUAL_OBSERVATION_MISSING"
    value = actual.get("value") if status == "AVAILABLE" else None
    return {"rows": [{
        "period": row["period"], "segment": row["segment"], "forecast": source["value"],
        "forecast_as_of": saved["as_of"], "actual": value, "actual_as_of": engine.repo.metadata()["coverage"],
        "difference": None if value is None else value - source["value"],
        "status": status,
        "open_plan": target.model_dump(),
    }], "metric": ACTUAL, "source_analysis_id": request.analysis_id}


if __name__ == "__main__":
    main()
