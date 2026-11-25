"""Bounded verified context for follow-up planning; raw samples stay server/UI only."""

from .identity import canonical

_ALLOWED = {
    "segment_ref",
    "predicate",
    "metric",
    "metric_value",
    "numerator",
    "denominator",
    "sample_n",
    "comparison_n",
    "benchmark",
    "delta",
    "excess_bad_exposure",
    "maturity_status",
    "uncertainty",
    "partner_id",
    "applications",
    "approvals",
    "approval_rate",
    "loans",
    "risk",
    "risk_delta",
    "volume_delta",
    "economic_status",
    "missing_inputs",
    "cohort",
    "current_mob",
    "reference_mob",
    "early_metric",
    "reference",
    "flag",
    "npl30_4mob",
    "dates",
    "values",
    "deltas",
    "n_by_period",
    "is_consecutive_deterioration",
    "is_significant",
    "status",
}


def preview(artifact, max_bytes=9000):
    kind = artifact.get("provenance", {}).get("plan", {}).get("request", {}).get("kind")
    context = {
        k: artifact[k]
        for k in (
            "analysis_id",
            "snapshot_id",
            "as_of",
            "metric",
            "metric_versions",
            "status",
            "forecast_status",
            "missing_inputs",
        )
        if k in artifact
    }
    context["kind"] = kind
    if kind == "sample":
        context.update(
            {
                k: artifact[k]
                for k in ("grain", "eligible_count", "returned_count", "truncated", "method")
                if k in artifact
            }
        )
        context["raw_rows_omitted"] = True
        return context
    rows = artifact.get("rows", [])
    context.update({"rows": [], "total_rows": len(rows)})
    for row in rows[:5]:
        selected = {k: v for k, v in row.items() if k in _ALLOWED}
        if row.get("decomposition"):
            selected["decomposition"] = {
                k: v for k, v in row["decomposition"].items() if k != "components"
            }
        candidate = context | {"rows": context["rows"] + [selected]}
        if len(canonical(candidate).encode()) > max_bytes:
            break
        context = candidate
    context["preview_rows"] = len(context["rows"])
    return context
