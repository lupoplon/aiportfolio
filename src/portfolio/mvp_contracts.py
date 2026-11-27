"""Typed basic operations and scenario plans, extending the established router."""

from typing import Literal

from pydantic import Field

from .contracts import Action, Condition, Strict


class ScopedRequest(Strict):
    snapshot_id: str | None = None
    actions: list[Action] = Field(default_factory=list, max_length=20)


class SampleRequest(ScopedRequest):
    kind: Literal["sample"]
    source: Literal["loans", "applications"] | None = None
    columns: list[str] = Field(default_factory=list, max_length=20)
    limit: int = Field(default=20, ge=1, le=100)


class DiscoveryRequest(ScopedRequest):
    kind: Literal["discover_segments"]
    metric: str | None = None
    features: list[str] = Field(
        default_factory=lambda: ["channel", "score"], min_length=1, max_length=6
    )
    score_edges: list[float] = Field(
        default_factory=lambda: [0, 500, 550, 700, 1000], min_length=2, max_length=12
    )
    max_depth: int = Field(default=2, ge=1, le=2)
    max_candidates: int = Field(default=100, ge=1, le=100)
    min_n: int = Field(default=200, ge=200)
    min_effect: float = Field(default=0.01, ge=0)
    seed: int = Field(default=42, ge=0)
    resamples: int = Field(default=199, ge=99, le=999)
    multiple_test_policy: Literal["exploratory_no_significance", "bonferroni_hoeffding"] = (
        "exploratory_no_significance"
    )
    alpha: float = Field(default=0.05, gt=0, lt=1)


class TrendRequest(ScopedRequest):
    kind: Literal["consecutive_deterioration"]
    group_scope: Literal["registered_defaults", "current_context"] = "registered_defaults"
    metric: str | None = None
    min_n: int = Field(default=200, ge=1)
    min_delta: float = Field(default=0, ge=0)


class EarlyRequest(ScopedRequest):
    kind: Literal["early_warning"]
    group_scope: Literal["registered_defaults", "current_context"] = "registered_defaults"
    metric: str = "first_payment_delay"
    current_mob: int = Field(default=1, ge=1, le=3)
    min_n: int = Field(default=200, ge=1)
    min_effect: float = Field(default=0, ge=0)


class PartnerRequest(ScopedRequest):
    kind: Literal["partner_diagnostics"]
    metric: str | None = None
    min_n: int = Field(default=200, ge=1)


class SegmentRequest(Strict):
    kind: Literal["segment"]
    action: Literal["save", "drill_down", "evidence", "list", "open_saved"]
    analysis_id: str | None = None
    version: int = Field(default=1, ge=1)
    row: int = Field(default=0, ge=0)
    alternative: int = Field(default=0, ge=0)
    component: int | None = Field(default=None, ge=0)
    name: str = Field(default="", max_length=100)


class MonitorRuleRequest(Strict):
    kind: Literal["monitor_rule"]
    action: Literal["draft", "activate", "list"]
    name: str = Field(default="risk monitor", min_length=1, max_length=100)
    monitor_id: str | None = None
    metric: str = "npl30_4mob"
    predicate: list[Condition] = Field(default_factory=list, max_length=30)
    segment_id: str | None = None
    segment_version: int | None = Field(default=None, ge=1)
    threshold: float = Field(default=0.08, ge=0)
    min_n: int = Field(default=200, ge=1)
    rule_type: Literal["threshold", "consecutive_deterioration"] = "threshold"
    min_delta: float = Field(default=0, ge=0)
    recovery: bool = True


class EconomicRequest(ScopedRequest):
    kind: Literal["economic_availability"]
    metrics: list[Literal["Profit", "NPV", "EL", "CoR", "RAROC", "RORWA"]] = Field(
        default_factory=lambda: ["Profit", "NPV"], min_length=1, max_length=6
    )


MVP_REQUESTS = {
    "sample": SampleRequest,
    "discover_segments": DiscoveryRequest,
    "consecutive_deterioration": TrendRequest,
    "early_warning": EarlyRequest,
    "economic_availability": EconomicRequest,
    "partner_diagnostics": PartnerRequest,
    "segment": SegmentRequest,
    "monitor_rule": MonitorRuleRequest,
}
