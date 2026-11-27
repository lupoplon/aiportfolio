"""Bounded deterministic analytical tools shared by manual and machine callers."""

import os
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .anomalies import evaluate
from .contracts import AnalysisRequest, AnomalyRequest, ComparisonRequest, Group, Plan, Rule, Strict
from .mvp_contracts import (
    DiscoveryRequest,
    EarlyRequest,
    EconomicRequest,
    PartnerRequest,
    SampleRequest,
    ScopedRequest,
    TrendRequest,
)
from .operators import discover, early_warning, partners, trend


class ReadRuleCheckRequest(AnomalyRequest):
    action: Literal["run"] = "run"
    rule: Rule


class GroupTableRequest(ScopedRequest):
    kind: Literal["group_table"]


class AttributeCardsRequest(ScopedRequest):
    kind: Literal["attribute_cards"]
    features: list[Group] = Field(min_length=1, max_length=200)
    offset: int = Field(default=0, ge=0)
    page_size: int = Field(default=100, ge=1, le=100)


class PairRankRequest(ScopedRequest):
    kind: Literal["pair_rank"]
    features: list[Group] = Field(min_length=2, max_length=8)
    min_n: int = Field(default=50, ge=10)


class RiskTreeRequest(ScopedRequest):
    kind: Literal["risk_tree"]
    depth: int = Field(default=4, ge=1, le=6)
    min_leaf: int = Field(default=50, ge=10, le=10000)


class ForecastSignalsRequest(ScopedRequest):
    kind: Literal["forecast_signals"]
    threshold: float = Field(default=0.08, ge=0, le=1)
    min_n: int = Field(default=200, ge=30)


class ForecastCompareRequest(ScopedRequest):
    kind: Literal["forecast_compare"]
    analysis_id: str
    row: int = Field(ge=0)


class ToolBudget(Strict):
    max_rows: int = Field(default=10000, ge=1, le=10000)
    max_candidates: int = Field(default=100, ge=1, le=100)


class AnalysisToolCall(Strict):
    plan: Plan
    operation: Annotated[
        AnalysisRequest
        | GroupTableRequest
        | RiskTreeRequest
        | PairRankRequest
        | AttributeCardsRequest
        | ForecastSignalsRequest
        | ForecastCompareRequest
        | SampleRequest
        | DiscoveryRequest
        | TrendRequest
        | EarlyRequest
        | PartnerRequest
        | EconomicRequest
        | ComparisonRequest
        | ReadRuleCheckRequest,
        Field(discriminator="kind"),
    ]
    snapshot_id: str | None = None
    budget: ToolBudget = Field(default_factory=ToolBudget)

    @model_validator(mode="after")
    def validate_budget_and_snapshot(self):
        snapshots = {
            s
            for s in (
                self.snapshot_id,
                self.plan.snapshot_id,
                getattr(self.operation, "snapshot_id", None),
            )
            if s is not None
        }
        if len(snapshots) > 1:
            raise ValueError("Противоречивые snapshot_id")
        if (
            isinstance(self.operation, SampleRequest)
            and self.operation.limit > self.budget.max_rows
        ):
            raise ValueError("Sample превышает бюджет строк")
        if (
            isinstance(self.operation, DiscoveryRequest)
            and self.operation.max_candidates > self.budget.max_candidates
        ):
            raise ValueError("Поиск превышает бюджет кандидатов")
        return self


class AnalysisTools:
    def __init__(self, app):
        self.app = app

    def catalog(self):
        return {
            "business_effects": [],
            "persisted_outputs": ["immutable_analysis_artifact"],
            "operations": [
                {
                    "kind": kind,
                    "enabled": kind
                    not in {
                        "discover_segments",
                        "consecutive_deterioration",
                        "early_warning",
                        "partner_diagnostics",
                    }
                    or os.getenv("EDA_MVP_ENABLED", "0") == "1",
                }
                for kind in (
                    "analysis",
                    "group_table",
                    "risk_tree",
                    "pair_rank",
                    "attribute_cards",
                    "forecast_signals",
                    "forecast_compare",
                    "sample",
                    "comparison",
                    "anomaly",
                    "discover_segments",
                    "consecutive_deterioration",
                    "early_warning",
                    "partner_diagnostics",
                    "economic_availability",
                )
            ],
            "input_schema": AnalysisToolCall.model_json_schema(),
        }

    def bind(self, call: AnalysisToolCall | dict, *, plan=None, snapshot_id=None) -> AnalysisToolCall:
        """Combine an explicit working context with every saved snapshot pin."""
        call = AnalysisToolCall.model_validate(call)
        call = AnalysisToolCall.model_validate_json(call.model_dump_json())
        pins = {
            pin for pin in (
                call.snapshot_id, call.plan.snapshot_id,
                getattr(call.operation, "snapshot_id", None), snapshot_id,
                plan.snapshot_id if plan is not None else None,
            ) if pin is not None
        }
        if len(pins) > 1:
            raise ValueError("Противоречивые snapshot_id")
        snapshot = (next(iter(pins)) if pins else self.app.archive.current()
                    if call.operation.kind == "forecast_signals" else self.app.archive.latest())
        value = call.model_dump() | {"snapshot_id": snapshot}
        if plan is not None:
            value["plan"] = plan.model_dump()
        # Canonical validation also catches mutated model instances and budget changes.
        return AnalysisToolCall.model_validate_json(AnalysisToolCall.model_validate(value).model_dump_json())

    def execute(self, call, engine):
        """One deterministic dispatch for published tools and draft previews."""
        plan = self.app.apply(call.plan, call.operation.actions, engine=engine)
        pinned = plan.model_copy(update={"snapshot_id": call.snapshot_id})
        request = call.operation
        if request.kind == "analysis":
            data = engine.run(pinned)
        elif request.kind in {"group_table", "pair_rank", "attribute_cards"}:
            from .research_views import attribute_cards, group_result, rank_pairs

            if request.kind == "group_table":
                data = group_result(engine, pinned)
            elif request.kind == "attribute_cards":
                data = attribute_cards(engine, pinned, request, call.budget.max_rows)
            else:
                data = rank_pairs(engine, pinned, request)
        elif request.kind == "risk_tree":
            from .risk_tree import risk_tree

            data = risk_tree(engine, pinned, request)
        elif request.kind == "forecast_signals":
            from .vintage_forecast import signals

            data = signals(engine, pinned, request)
        elif request.kind == "forecast_compare":
            from .vintage_forecast import compare

            data = compare(self.app, engine, call.snapshot_id, request)
        elif request.kind == "comparison":
            data = self.app.compare(pinned, request, engine=engine)
        elif request.kind == "anomaly":
            data = evaluate(engine, pinned, request.rule, self.app.ci_method)
        else:
            data = execute_read_operation(engine, pinned, request)
        if len(data.get("rows", [])) > call.budget.max_rows:
            raise ValueError("Результат превышает бюджет строк")
        return plan, pinned, data

    def run(self, call: AnalysisToolCall | dict):
        with self.app.repo.lock:
            bound = self.bind(call)
            snapshot = bound.snapshot_id
            engine = self.app.archive.engine(snapshot)
            plan, pinned, data = self.execute(bound, engine)
            request = bound.operation
            provenance = (
                pinned.model_dump()
                if request.kind == "analysis"
                else {"base_plan": pinned.model_dump(), "request": request.model_dump()}
            )
            artifact = self.app.archive.persist(provenance, snapshot, data)
            if request.kind == "forecast_signals":
                from .identity import digest

                known = {item["name"] for item in self.app.repo.objects("forecast_view")}
                for index, row in enumerate(data["rows"]):
                    if row["forecast"] is None:
                        continue
                    identity = digest([snapshot, row["rule_id"], row["period"], row["prediction"]["basis_id"]])
                    if identity not in known:
                        self.app.repo.save("forecast_view", identity, {
                            "analysis_id": artifact["analysis_id"], "index": index,
                        })
                        known.add(identity)
            return {"kind": request.kind, "plan": plan.model_dump(), "data": artifact}


def execute_read_operation(engine, plan, request):
    if request.kind == "sample":
        engine.validate(plan)
        engine._load()
        c = engine.c
        source = request.source or (
            "applications"
            if plan.metrics
            and all(c.metrics[mid]["family"] == "application" for mid in plan.metrics)
            else "loans"
        )
        id_role = "application_id" if source == "applications" else "loan_id"
        columns = request.columns or [
            c.col(id_role, source),
            c.col("score", source),
            c.col("channel", source),
        ]
        allowed = {
            c.col(id_role, source),
            *[
                name
                for name in c.dimensions()
                if name in {f["name"] for f in c.tables[source]["fields"].values()}
            ],
        }
        if source == "applications":
            allowed.update(c.dimensions())
            allowed.update(c.col(role, "applications") for role in ("decision", "application_date"))
            allowed.add(c.col("loan_id"))
        if len(set(columns)) != len(columns) or not set(columns) <= allowed:
            raise ValueError("Недопустимые колонки sample")
        for f in plan.filters:
            if source == "applications" and f.field == c.col("decision", "applications"):
                continue
            c.field(f.field, "loans" if source == "applications" else source)
        from .data import mob, month
        from .engine import condition_matches

        if source == "applications":
            from .application_metrics import select

            rows = select(engine, plan)
        else:
            rows = [r for r in engine._rows(source)
                    if all(condition_matches(r.get(f.field), f.op, f.value) for f in plan.filters)]
        origin = c.col(
            "application_date" if source == "applications" else "origination_date", source
        )
        rows = [
            r
            for r in rows
            if (not plan.period_from or month(r[origin]) >= month(plan.period_from))
            and (not plan.period_to or month(r[origin]) <= month(plan.period_to))
        ]
        if plan.mature_only and source == "loans":
            h = max((c.metrics[mid].get("horizon", 0) for mid in plan.metrics), default=0)
            rows = [r for r in rows if mob(r[origin], engine.coverage) >= h]
        rows.sort(key=lambda r: r[c.col(id_role, source)])
        data = {
            "rows": [{k: r.get(k) for k in columns} for r in rows[: request.limit]],
            "returned_count": min(len(rows), request.limit),
            "eligible_count": len(rows),
            "truncated": len(rows) > request.limit,
            "grain": "application" if source == "applications" else "loan",
            "method": "stable_business_key_order",
            "order_by": c.col(id_role, source),
            "applied_predicate": [f.model_dump() for f in plan.filters],
            "warnings": ["Illustrative sample; metrics use the complete eligible population."],
        }
    elif request.kind in {
        "discover_segments",
        "consecutive_deterioration",
        "early_warning",
        "partner_diagnostics",
    }:
        if os.getenv("EDA_MVP_ENABLED", "0") != "1":
            raise ValueError("MVP operations disabled")
        data = {
            "discover_segments": discover,
            "consecutive_deterioration": trend,
            "early_warning": early_warning,
            "partner_diagnostics": partners,
        }[request.kind](engine, plan, request)
    elif request.kind == "economic_availability":
        required = {
            "Profit": ["funding_curve", "cost_allocation", "validated_EL_or_accounting_impairment"],
            "NPV": ["expected_cashflows", "discount_curve", "cost_allocation"],
            "EL": ["validated_PD", "LGD", "EAD", "horizon_and_model_version"],
            "CoR": ["provision_expense", "average_gross_book", "annualization_policy"],
            "RAROC": ["risk_adjusted_profit", "approved_economic_capital"],
            "RORWA": ["reported_profit", "approved_regulatory_RWA"],
        }
        data = {
            "status": "UNAVAILABLE",
            "rows": [
                {
                    "metric": mid,
                    "status": "UNAVAILABLE",
                    "value": None,
                    "missing_inputs": required[mid],
                }
                for mid in request.metrics
            ],
            "warnings": [
                "Candidate definitions require approved methodology and verified sources."
            ],
        }
    else:
        raise ValueError("Неизвестная аналитическая операция")
    return data
