"""Single deterministic engine for controls, dialogue, anomaly checks and monitors."""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from datetime import date
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from typing import TYPE_CHECKING

from .contracts import Condition, Group, Plan, Value
from .periods import add_month, mob, month

if TYPE_CHECKING:
    from .data import Repository


def in_band(value, lower, upper) -> bool:
    return (lower is None or value >= lower) and (upper is None or value < upper)


def condition_matches(value, op: str, expected) -> bool:
    """SQL-like NULL semantics: ordinary comparisons never match unknown values."""
    if op == "is_null":
        return value is None
    if op == "not_null":
        return value is not None
    if value is None:
        return False
    if op == "outside_bands":
        return not any(in_band(value, lo, hi) for lo, hi in zip(expected[::2], expected[1::2]))
    if op in {"in", "not_in"}:
        if not isinstance(expected, list):
            raise ValueError("Ожидается список значений")
        return value in expected if op == "in" else value not in expected
    if expected is None or isinstance(expected, list):
        raise ValueError("Нужно непустое скалярное значение")
    return {
        "eq": lambda: value == expected,
        "ne": lambda: value != expected,
        "lt": lambda: value < expected,
        "lte": lambda: value <= expected,
        "gt": lambda: value > expected,
        "gte": lambda: value >= expected,
    }[op]()


class Engine:
    def __init__(self, repository: Repository, *, immutable=False):
        self.repo, self.c = repository, repository.catalog
        self.immutable = immutable

    def overview(self) -> Plan:
        return Plan.model_validate(self.c.data["presets"]["overview"])

    def controls(self) -> dict:
        """Available UI choices come from source facts and configured field types."""
        loans = self._rows("loans")
        snapshots = self.repo.records("monthly")
        from .application_metrics import select

        applications = select(self, Plan(), loans=loans)
        fields = {}
        for name in self.c.dimensions():
            _, spec = self.c.field(name)
            values = {row.get(name) for row in [*loans, *applications]}
            known = [value for value in values if value is not None]
            item = {"type": spec["type"], "present": spec.get("present", True)}
            if spec["type"] == "TEXT":
                item["values"] = sorted(values, key=lambda value: (value is not None, str(value)))
            else:
                item["minimum"] = min(known) if known else None
                item["maximum"] = max(known) if known else None
            if spec["type"] == "DATE":
                item["values"] = sorted(known)
            fields[name] = item
        decision = self.c.col("decision", "applications")
        fields[decision] = {"type": "INTEGER", "values": [0, 1, 2], "application_only": True}
        return {
            "months": {
                "vintage": sorted({month(row[self.c.col("origination_date")]) for row in loans}
                                  | {month(row[self.c.col("application_date", "applications")]) for row in applications}),
                "calendar": sorted(
                    {month(row[self.c.col("snapshot_date", "monthly")]) for row in snapshots}
                ),
            },
            "fields": fields,
            "max_groups": self.c.data["limits"]["max_groups"],
        }

    def validate(self, plan: Plan):
        c = self.c
        if not plan.metrics and not plan.statistics:
            raise ValueError("Выберите хотя бы одну метрику или статистику")
        if len(plan.metrics) != len(set(plan.metrics)):
            raise ValueError("Метрики повторяются")
        for metric in plan.metrics:
            spec = c.metrics.get(metric)
            if spec is None:
                raise ValueError(f"Неизвестная метрика: {metric}")
            calendar_family = spec["family"] == "stock"
            if plan.view != "segments" and calendar_family != (plan.view == "calendar"):
                raise ValueError("Метрики имеют разные временные оси; выберите совместимый набор")
        if plan.statistics and plan.view not in {"vintage", "segments"}:
            raise ValueError("Статистики на выдачу требуют винтажную ось")
        if len({g.field for g in plan.groups}) != len(plan.groups):
            raise ValueError("Поле группировки повторяется")
        decision = c.col("decision", "applications")
        for item in [*plan.filters, *plan.groups, *plan.statistics]:
            if item.field == decision:
                if plan.statistics or not all(c.metrics[mid]["family"] == "application" for mid in plan.metrics):
                    raise ValueError("Отбор по решению доступен для метрик заявок")
                if hasattr(item, "kind") and item.kind != "category":
                    raise ValueError("Решение группируется по исходу заявки")
                if hasattr(item, "op"):
                    values = item.value if isinstance(item.value, list) else [item.value]
                    if item.op not in {"eq", "ne", "in", "not_in"} or any(value not in (0, 1, 2) for value in values):
                        raise ValueError("Выберите один из трёх исходов заявки")
                continue
            _, spec = c.field(item.field)
            if spec.get("present") is False:
                raise ValueError("FIELD_ABSENT: поле отсутствует в этом снимке: " + item.field)
            if item.field not in c.dimensions():
                raise ValueError("Поле не разрешено для анализа")
            if (
                hasattr(item, "kind")
                and item.kind == "bucket"
                and spec["type"] not in {"MONEY", "REAL", "INTEGER"}
            ):
                raise ValueError("Числовые интервалы требуют числовое поле")
        for group in plan.groups:
            if group.kind == "bands":
                self._validate_band_values(
                    group.field, [value for band in group.bands for value in (band.lower, band.upper)]
                )
        for condition in plan.filters:
            if condition.op == "outside_bands":
                assert isinstance(condition.value, list)
                self._validate_band_values(condition.field, condition.value)
        for stat in plan.statistics:
            _, spec = c.field(stat.field)
            if stat.op not in {"count", "count_distinct", "missing_count"} and spec["type"] not in {
                "MONEY",
                "REAL",
                "INTEGER",
            }:
                raise ValueError("Статистика требует числовое поле")
        for value in [plan.period_from, plan.period_to, plan.rank_date]:
            if value is not None:
                date.fromisoformat(value)
        if plan.period_from and plan.period_to and plan.period_from > plan.period_to:
            raise ValueError("Начало периода позже конца")
        if (
            plan.view == "segments"
            and plan.top_n
            and len(plan.metrics) > 1
            and not plan.rank_metric
        ):
            raise ValueError("Укажите метрику рейтинга сегментов")
        if plan.rank_metric is not None and plan.rank_metric not in plan.metrics:
            raise ValueError("Метрика ранжирования должна присутствовать в анализе")

    def _validate_band_values(self, field, bounds):
        _, spec = self.c.field(field)
        if spec["type"] == "TEXT":
            raise ValueError("Категориальное поле требует category")
        for value in bounds:
            if value is None:
                continue
            if spec["type"] == "DATE":
                if not isinstance(value, str):
                    raise ValueError("Граница даты должна быть строкой YYYY-MM-DD")
                date.fromisoformat(value)
            elif not isinstance(value, (int, float)):
                raise ValueError("Числовое поле требует числовые границы")

    def _rows(self, role: str) -> list[dict]:
        fields = self.c.tables[role]["fields"].values()
        money = {f["name"] for f in fields if f["type"] == "MONEY"}
        return [
            {k: v / 100 if k in money and v is not None else v for k, v in r.items()}
            for r in self.repo.records(role)
        ]

    def _load(self):
        if self.immutable and hasattr(self, "coverage"):
            return
        self.loans = self._rows("loans")
        self.history = defaultdict(dict)
        for row in self._rows("monthly"):
            self.history[row[self.c.col("loan_id", "monthly")]][
                month(row[self.c.col("snapshot_date", "monthly")])
            ] = row
        meta = self.repo.metadata()
        if not meta.get("coverage"):
            raise ValueError("Сначала загрузите данные")
        self.coverage = month(meta["coverage"])

    def selected(self, plan: Plan) -> list[dict]:
        return [
            r
            for r in self.loans
            if all(condition_matches(r.get(f.field), f.op, f.value) for f in plan.filters)
        ]

    def _label(self, loan: dict, group: Group, conditions: dict | None = None) -> str:
        value = loan.get(group.field)
        def record(label: str, filters: list[tuple[str, Value | list[Value]]]) -> str:
            if conditions is not None:
                key = (group.field, label)
                if key not in conditions:
                    conditions[key] = [
                        Condition.model_validate({"field": group.field, "op": op, "value": bound}).model_dump()
                        for op, bound in filters
                    ]
            return label

        if value is None:
            return record(getattr(self, "null_labels", {}).get(group.field, "Unknown"), [("is_null", None)])
        if group.kind == "category":
            if group.field == self.c.col("decision", "applications"):
                labels = self.c.tables["applications"]["fields"]["decision"].get("value_labels", {})
                return record(labels.get(str(value), str(value)), [("eq", value)])
            return record(str(value), [("eq", value)])
        if group.kind == "bucket":
            assert group.width is not None
            step, origin = Decimal(str(group.width)), Decimal(str(group.origin))
            index = ((Decimal(str(value)) - origin) / step).to_integral_value(rounding=ROUND_FLOOR)
            lower = index * step + origin
            upper = lower + step
            if upper <= lower:
                raise ValueError("Шаг интервала слишком мал для диапазона значений")
            label = f"[{lower.normalize():f}, {upper.normalize():f})"
            if conditions is None:
                return label
            filters: list[tuple[str, Value | list[Value]]] = []
            for op, bound in (("gte", lower), ("lt", upper)):
                cutoff: int | float
                if isinstance(value, int):
                    cutoff = int(bound.to_integral_value(rounding=ROUND_CEILING))
                else:
                    cutoff = float(bound)
                    if math.isfinite(cutoff) and Decimal(str(cutoff)) < bound:
                        cutoff = math.nextafter(cutoff, math.inf)
                    if not math.isfinite(cutoff):
                        continue
                filters.append((op, cutoff))
            return record(label, filters or [("not_null", None)])
        for band in group.bands:
            if in_band(value, band.lower, band.upper):
                band_filters: list[tuple[str, Value | list[Value]]] = [
                    (op, bound) for op, bound in (("gte", band.lower), ("lt", band.upper))
                    if bound is not None
                ]
                return record(band.label, band_filters or [("not_null", None)])
        excluded = [bound for band in group.bands for bound in (band.lower, band.upper)]
        return record(getattr(self, "residual_labels", {}).get(group.field, "Вне заданных групп"), [("outside_bands", excluded)])

    def _observation(self, loan, at):
        rows = self.history[loan[self.c.col("loan_id")]]
        if at in rows:
            return rows[at]
        # Only confirmed closure is terminal evidence, never last-known active state.
        closed = [
            r
            for dt, r in rows.items()
            if dt <= at and r[self.c.col("status", "monthly")] == self.c.data["closed_status"]
        ]
        return closed[-1] if closed else None

    def measure(self, loans: list[dict], spec: dict, at: str, plan: Plan) -> dict:
        c = self.c
        amount_key, origin_key = c.col("original_principal_amount"), c.col("origination_date")
        family, op = spec["family"], spec["op"]
        n = len(loans)
        amount, bad_amount, count, bad_count = 0.0, 0.0, 0, 0
        observed_mobs, preliminary = [], False
        if family == "stat":
            return self.statistic(loans, c.col(spec["field"]), op)
        for loan in loans:
            original = loan[amount_key]
            if family == "origination":
                amount += original
                count += 1
                continue
            target = spec.get("horizon", plan.horizon)
            available = mob(loan[origin_key], self.coverage)
            observed = min(target, available)
            if family in {"point", "cumulative"}:
                preliminary |= observed < target
                observed_mobs.append(observed)
                cutoff = add_month(loan[origin_key], observed)
                amount += original
                count += 1
                if family == "cumulative":
                    if any(
                        self._observation(loan, add_month(loan[origin_key], i)) is None
                        for i in range(observed + 1)
                    ):
                        return {"value": None, "status": "MISSING_OBSERVATION", "sample": n}
                    hist = self.history[loan[c.col("loan_id")]]
                    bad = any(
                        r[c.col("days_past_due", "monthly")] >= spec["threshold"]
                        for dt, r in hist.items()
                        if dt <= cutoff
                    )
                    bad_amount += original if bad else 0
                    bad_count += int(bad)
                    continue
                obs = self._observation(loan, cutoff)
            else:
                obs = self._observation(loan, at)
            if obs is None:
                return {"value": None, "status": "MISSING_OBSERVATION", "sample": n}
            active = obs[c.col("status", "monthly")] == c.data["active_status"]
            balance = obs[c.col("principal_balance", "monthly")] if active else 0
            bad = active and obs[c.col("days_past_due", "monthly")] >= spec.get("threshold", 0)
            if family == "stock":
                amount += max(0, balance)
                count += int(active)
            bad_amount += balance if bad else 0
            bad_count += int(bad)
        numerators = {
            "amount": amount,
            "count": count,
            "mean": amount,
            "ratio": bad_amount,
            "account_ratio": bad_count,
            "bad_amount": bad_amount,
            "bad_count": bad_count,
        }
        numerator = numerators[op]
        denominator = (
            amount if op == "ratio" else count if op in {"mean", "account_ratio"} else None
        )
        value = (
            numerator / denominator if denominator else (None if denominator == 0 else numerator)
        )
        status = "PRELIMINARY" if preliminary else "AVAILABLE"
        if not loans:
            status, value = "NO_OBSERVATIONS", None
        elif denominator == 0:
            status = "ZERO_DENOMINATOR"
        contribution_base = amount if op == "mean" else numerator
        return {
            "value": value,
            "numerator": numerator,
            "denominator": denominator,
            "component": contribution_base,
            "sample": n if family != "stock" else count,
            "status": status,
            "target_mob": spec.get("horizon", plan.horizon)
            if family in {"point", "cumulative"}
            else None,
            "observed_mob": [min(observed_mobs), max(observed_mobs)] if observed_mobs else None,
        }

    @staticmethod
    def statistic(loans, field, op, q=0.5):
        values = [loan[field] for loan in loans if loan.get(field) is not None]
        result = {
            "sample": len(loans),
            "observed_sample": len(values),
            "status": "AVAILABLE",
            "component": None,
        }
        if op == "count":
            value = len(values)
        elif op == "count_distinct":
            value = len(set(values))
        elif op == "missing_count":
            value = len(loans) - len(values)
        elif not values:
            value = None
            result["status"] = "MISSING_FEATURE_VALUES" if loans else "NO_OBSERVATIONS"
        elif op == "quantile":
            v = sorted(values)
            pos = (len(v) - 1) * q
            lo = math.floor(pos)
            value = v[lo] + (v[min(lo + 1, len(v) - 1)] - v[lo]) * (pos - lo)
        else:
            value = {
                "sum": sum,
                "mean": statistics.mean,
                "min": min,
                "max": max,
                "median": statistics.median,
                "stddev": statistics.pstdev,
            }[op](values)
        return result | {"value": value}

    def run(self, plan: Plan, *, group_table: bool = False, research_details: bool = False,
            enforce_row_limit: bool = True) -> dict:
        self.validate(plan)
        self._load()
        selected = self.selected(plan)
        c = self.c
        has_applications = any(c.metrics[mid]["family"] == "application" for mid in plan.metrics)
        has_loans = any(c.metrics[mid]["family"] != "application" for mid in plan.metrics) or bool(plan.statistics)
        application_date = c.col("application_date", "applications")
        decision = c.col("decision", "applications")
        applications = []
        if has_applications:
            from .application_metrics import select

            applications = select(self, plan)
        all_dates = sorted(
            ({month(r[c.col("origination_date")]) for r in selected} if has_loans else set())
            | {month(r[application_date]) for r in applications}
            if plan.view in {"vintage", "segments"}
            else ({dt for history in self.history.values() for dt in history} | {
                month(item["observation_date"])
                for item in self.repo.metadata().get("quality", {}).get("excluded_observations", [])
            })
        )
        dates = [
            dt
            for dt in all_dates
            if (not plan.period_from or dt >= month(plan.period_from))
            and (not plan.period_to or dt <= month(plan.period_to))
        ]
        application_period = None
        if has_applications and plan.period_from and plan.period_to:
            start, end = month(plan.period_from), month(plan.period_to)
            observed = {month(row[application_date]) for row in applications}
            missing = []
            current = start
            while current <= end:
                if current not in observed:
                    missing.append(current)
                if current == end:
                    break
                current = add_month(current, 1)
            application_period = {"from": start, "to": end, "missing_months": missing}
        if group_table and plan.view == "calendar":
            dates = dates[-1:]
        observed_period = [dates[0], dates[-1]] if dates else []
        if plan.view == "segments":
            selected = [r for r in selected if month(r[c.col("origination_date")]) in dates]
            if plan.mature_only:
                horizons = [
                    c.metrics[mid].get("horizon", plan.horizon)
                    for mid in plan.metrics
                    if c.metrics[mid]["family"] in {"point", "cumulative"}
                ]
                selected = [
                    r
                    for r in selected
                    if all(mob(r[c.col("origination_date")], self.coverage) >= h for h in horizons)
                ]
            dates = [self.coverage]
        from .vintage_forecast import ACTUAL, FORECAST, load_model, measure as measure_forecast

        metric_specs = [(mid, c.metrics[mid]) for mid in plan.metrics]
        forecast_requested = FORECAST in plan.metrics
        forecast_model = load_model(plan.forecast_model_version, self.repo.metadata()["coverage"]) if forecast_requested else None
        statistic_specs = [(f"stat:{s.field}:{s.op}:{s.q:g}", s) for s in plan.statistics]
        columns = [
            {
                "id": "period",
                "title": ("Месяц заявки / выдачи" if has_applications and has_loans else "Месяц заявки" if has_applications else "Месяц выдачи") if plan.view == "vintage" else "Отчётный месяц",
                "unit": "date",
            }
        ]
        if plan.view == "segments":
            columns = []
        columns += [
            {"id": g.field, "title": c.field(g.field, "applications" if g.field == decision else "loans")[1].get("title", g.field), "unit": "category"}
            for g in plan.groups
        ]
        columns += [
            {"id": mid, "title": c.metric_title(mid), "unit": spec["unit"]} for mid, spec in metric_specs
        ]
        columns += [
            {"id": key, "title": f"{s.op}({s.field})", "unit": "number"}
            for key, s in statistic_specs
        ]
        buckets, populations = {}, {}
        application_buckets, application_populations = {}, {}

        def unique_label(base, occupied):
            label, number = base, 1
            while label in occupied:
                label = f"{base} [{number}]"
                number += 1
            return label

        self.null_labels, self.residual_labels = {}, {}
        for group in plan.groups:
            occupied = {str(r[group.field]) for r in [*selected, *applications] if r.get(group.field) is not None}
            occupied.update(b.label for b in group.bands)
            self.null_labels[group.field] = unique_label("Не заполнено" if group_table else "Unknown", occupied)
            occupied.add(self.null_labels[group.field])
            self.residual_labels[group.field] = unique_label("Вне заданных групп", occupied)
        group_conditions: dict | None = {} if group_table else None
        for at in dates:
            population = (
                [r for r in selected if month(r[c.col("origination_date")]) == at]
                if plan.view == "vintage"
                else selected
                if plan.view == "segments"
                else [r for r in selected if month(r[c.col("origination_date")]) <= at]
            )
            populations[at] = population
            app_population = (
                [r for r in applications if month(r[application_date]) == at]
                if plan.view != "segments" else
                [r for r in applications
                 if (not plan.period_from or month(r[application_date]) >= month(plan.period_from))
                 and (not plan.period_to or month(r[application_date]) <= month(plan.period_to))]
            )
            application_populations[at] = app_population
            for application in app_population:
                key = (at, tuple(self._label(application, g, group_conditions) for g in plan.groups))
                application_buckets.setdefault(key, []).append(application)
                buckets.setdefault(key, [])
            grouped = defaultdict(list)
            for loan in population if has_loans else []:
                grouped[tuple(self._label(loan, g, group_conditions) for g in plan.groups)].append(loan)
            if not plan.groups:
                grouped[()] = population
            for group_key, loans in grouped.items():
                buckets[(at, group_key)] = loans

        def calculate(at, key, loans, app_members=None):
            from .application_metrics import measure as measure_applications

            app_members = application_buckets.get((at, key), []) if app_members is None else app_members
            evidence = {}
            for mid, spec in metric_specs:
                if mid == FORECAST:
                    evidence[mid] = measure_forecast(self, loans, forecast_model)
                elif spec["family"] == "application":
                    evidence[mid] = measure_applications(app_members, spec, c)
                else:
                    evidence[mid] = self.measure(loans, spec, at, plan)
                    if mid == ACTUAL and forecast_requested and evidence[mid]["status"] == "PRELIMINARY":
                        evidence[mid].update(value=None, status="IMMATURE_COHORT")
            evidence.update(
                {mid: self.statistic(loans, s.field, s.op, s.q) for mid, s in statistic_specs}
            )
            row = {
                "period": at,
                **{g.field: value for g, value in zip(plan.groups, key)},
                **{mid: e["value"] for mid, e in evidence.items()},
                "_sample": len(app_members) if has_applications and not has_loans else len(loans),
                "_evidence": evidence,
            }
            if research_details and has_loans:
                principal = c.col("original_principal_amount")
                row["_research"] = {"issued": sum(loan[principal] or 0 for loan in loans)}
                for mid, spec in metric_specs:
                    if (spec.get("threshold") is not None
                            and spec["family"] in {"stock", "point", "cumulative"}):
                        bad = self.measure(loans, spec | {"op": "bad_count"}, at, plan)
                        row["_research"]["bad_count"] = bad["value"]
                        break
            if group_conditions is not None:
                row["_conditions"] = [
                    condition for group, value in zip(plan.groups, key)
                    for condition in group_conditions.get((group.field, value), [])
                ]
            return row

        computed = {key: calculate(*key, loans) for key, loans in buckets.items()}
        if plan.min_sample:
            valid_groups = {key for _, key in buckets}
            for at in dates:
                for key in list(valid_groups):
                    row = computed.get((at, key))
                    if (
                        not row
                        or min((e["sample"] for e in row["_evidence"].values()), default=0)
                        < plan.min_sample
                    ):
                        valid_groups.discard(key)
            computed = {k: r for k, r in computed.items() if k[1] in valid_groups}
            buckets = {k: r for k, r in buckets.items() if k[1] in valid_groups}
        membership, ranking_date = None, None
        has_other = False
        if plan.top_n and plan.groups:
            eligible_dates = [
                at
                for (at, _), row in computed.items()
                if not plan.mature_only
                or all(e["status"] != "PRELIMINARY" for e in row["_evidence"].values())
            ]
            ranking_date = (
                month(plan.rank_date)
                if plan.rank_date and plan.view != "segments"
                else max(eligible_dates, default=None)
            )
            scores = {key: -math.inf for _, key in computed}
            for (at, key), row in computed.items():
                if at != ranking_date:
                    continue
                metric = plan.rank_metric or (
                    plan.metrics[0] if plan.view == "segments" and len(plan.metrics) == 1 else None
                )
                value = row.get(metric) if metric else row["_sample"]
                if value is not None:
                    scores[key] = max(scores.get(key, -math.inf), value)
            membership = sorted(scores, key=lambda key: (-scores[key], key))[: plan.top_n]
            has_other = any(key not in membership for _, key in buckets)
            combined = defaultdict(list)
            combined_applications = defaultdict(list)
            collapsed_key = tuple("Other" for _ in plan.groups)
            existing_keys = {key for _, key in buckets}
            number = 1
            while collapsed_key in existing_keys:
                collapsed_key = tuple(f"Other [{number}]" for _ in plan.groups)
                number += 1
            for (at, key), loans in buckets.items():
                target = (at, key if key in membership else collapsed_key)
                combined[target].extend(loans)
                combined_applications[target].extend(application_buckets.get((at, key), []))
            computed = {key: calculate(*key, loans, combined_applications[key]) for key, loans in combined.items()}
        rows = []
        for (at, key), row in sorted(computed.items()):
            if plan.mature_only and any(
                e["status"] == "PRELIMINARY" for e in row["_evidence"].values()
            ):
                continue
            if plan.contribution and plan.groups:
                baseline = calculate(at, (), populations[at], application_populations[at])
                for mid, spec in metric_specs:
                    if spec["family"] == "stat":
                        continue
                    e, base = row["_evidence"][mid], baseline["_evidence"][mid]
                    component, total = e.get("component"), base.get("component")
                    share = component / total if component is not None and total else None
                    row[mid + ":contribution"] = share
                    e["contribution"] = share
            rows.append(row)
        if plan.contribution and plan.groups:
            columns += [
                {"id": mid + ":contribution", "title": "Вклад · " + spec["title"], "unit": "ratio"}
                for mid, spec in metric_specs
                if spec["family"] != "stat"
            ]
        if plan.view == "segments":
            metric = plan.rank_metric or (plan.metrics[0] if len(plan.metrics) == 1 else None)
            if metric:
                rows.sort(
                    key=lambda row: (
                        row.get(metric) is None,
                        -(row.get(metric) or 0),
                        tuple(str(row[g.field]) for g in plan.groups),
                    )
                )
        if enforce_row_limit and len(rows) > c.data["limits"]["max_rows"]:
            raise ValueError("Слишком большой результат: сузьте период или разрез")
        changes = []
        series = defaultdict(list)
        for row in rows:
            series[tuple(row[g.field] for g in plan.groups)].append(row)
        for key, points in series.items():
            if len(points) < 2:
                continue
            first, last = points[0], points[-1]
            for mid, spec in metric_specs:
                a, b = first[mid], last[mid]
                if a is not None and b is not None:
                    changes.append(
                        {
                            "groups": dict(zip([g.field for g in plan.groups], key)),
                            "metric": mid,
                            "from": first["period"],
                            "to": last["period"],
                            "start": a,
                            "end": b,
                            "delta": b - a,
                            "relative_delta": (b - a) / a if a > 0 else None,
                            "unit": "percentage_points"
                            if spec["unit"] == "ratio"
                            else spec["unit"],
                            "percentage_points": (b - a) * 100 if spec["unit"] == "ratio" else None,
                        }
                    )
        return {
            "plan": plan.model_dump(),
            "columns": columns,
            "rows": rows,
            "changes": changes,
            **({"observed_period": observed_period} if plan.view == "segments" else {}),
            **({"application_period": application_period} if application_period else {}),
            "coverage": self.repo.metadata()["coverage"],
            "revision": self.repo.metadata()["revision"],
            "top_membership": membership,
            "ranking": {
                "metric": plan.rank_metric
                or (
                    plan.metrics[0] if plan.view == "segments" and len(plan.metrics) == 1 else None
                ),
                "date": ranking_date,
                "n": plan.top_n,
            }
            if plan.top_n
            else None,
            "warnings": (
                [
                    "Невызревшие значения отмечены как PRELIMINARY.",
                    "Изменения — наблюдаемая динамика, не доказательство причинной связи.",
                ]
                if any(e["status"] == "PRELIMINARY" for r in rows for e in r["_evidence"].values())
                else []
            )
            + (
                [
                    f"Other — группы вне Top {plan.top_n}; все фильтры сохранены. Рейтинг на {ranking_date}. Уберите Top N, чтобы показать все группы."
                ]
                if has_other
                else []
            ),
        }
