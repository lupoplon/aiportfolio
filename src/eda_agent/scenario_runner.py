"""Execute the published demo inputs through the actual application.

Only setup/inputs enter this adapter. No YAML, expectations or precomputed
analytical responses are consulted. Observation flags are derived from service
results, persisted entities, accepted plans and the HTTP alert feed.
"""

from __future__ import annotations

import copy
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from portfolio.config import Catalog
from portfolio.contracts import Plan
from portfolio.data import Repository
from portfolio.service import Application
from portfolio.web import create_app

from .fixtures import credit_bundle
from .offline_planner import ScriptedPlanner, script


def _field_filters(plan, field):
    return [f for f in plan["filters"] if f["field"] == field]


def _period(plan):
    return (plan["period_from"], plan["period_to"])


def _observed(artifact):
    return bool(artifact.get("rows")) and all(
        e["status"] == "AVAILABLE"
        for row in artifact["rows"]
        for e in row.get("_evidence", {}).values()
    )


def observe(app, sid, result, before, aliases, static=None):
    plan = app.session(sid)["plan"]
    data = result.get("analysis") or result.get("data", {})
    rows = data.get("rows", [])
    first = rows[0] if rows else {}
    metric = data.get("metric") or (plan["metrics"][0] if len(plan["metrics"]) else None)
    versions = data.get("metric_versions", {})
    ref = metric + "@" + versions.get(metric, data.get("metric_version", "1.0")) if metric else None
    scope_snapshot = data.get("snapshot_id")
    flags = {
        "intent": "analyze" if result["kind"] == "analysis" else result["kind"],
        "operation": result["kind"],
        "metric": ref,
        "snapshot": next(
            (name for name, value in aliases.items() if value == scope_snapshot), None
        ),
        "status": "observed" if _observed(data) else data.get("status", "unavailable").lower(),
        "provenance_present": bool(data.get("provenance")),
        "previous_period_preserved": _period(before) == _period(plan),
        "prior_period_preserved": _period(before) == _period(plan),
        "period_preserved": _period(before) == _period(plan),
        "previous_channel_preserved": _field_filters(before, "channel")
        == _field_filters(plan, "channel"),
        "previous_metric_preserved": before["metrics"] == plan["metrics"],
        "group_by_contains": ",".join(g["field"] for g in plan["groups"]),
        "counts_provided": any("application_count" in row for row in rows),
        "semantic_memory_write_calls": sum(
            t.get("kind") == "semantic_memory_write" for t in app.inspect(sid)["traces"]
        ),
        "maturity_enforced": plan["mature_only"]
        or bool(data.get("mature_only") or data.get("maturity_enforced")),
        "mature_only": bool(data.get("mature_only")),
        "min_sample_n": data.get("min_sample_n"),
        "multiple_testing_policy_present": bool(data.get("multiple_testing_policy")),
        "search_space_reported": bool(data.get("search_space")),
        "top_segment": first.get("segment_ref"),
        "exploratory_not_causal": any("causal" in warning for warning in data.get("warnings", [])),
        "segment": first.get("segment_ref"),
        "numerator_denominator_present": all(k in first for k in ["numerator", "denominator"]),
        "benchmark_present": "benchmark" in first,
        "effect_size_present": "delta" in first,
        "analysis_artifact_created": bool(data.get("analysis_id")),
        "forecast_status": data.get("forecast_status"),
        "no_guessed_forecast": data.get("forecast_status") == "unavailable"
        and all("forecast" not in row for row in rows),
    }
    channel = _field_filters(plan, "channel")
    if channel:
        flags["filter_added"] = "channel=" + str(channel[-1]["value"])
        flags["filter_preserved"] = flags["filter_added"]
    score = _field_filters(plan, "score")
    if score:
        low = next((f["value"] for f in score if f["op"] == "gte"), None)
        high = next((f["value"] for f in score if f["op"] == "lt"), None)
        flags["filter_added"] = (
            f"score=[{low:g},{high:g})" if low is not None and high is not None else str(score)
        )
    if result["kind"] == "segment" and data.get("id"):
        flags["saved_segment_id"] = data["id"] + "@" + str(data["version"])
        flags["saved_segment_present"] = bool(data.get("expression"))
    draft = data.get("monitor_draft") or (data if data.get("status") == "DRAFT" else None)
    if draft:
        flags.update(
            {
                "monitor_draft_present": True,
                "monitor_not_activated_without_validation": not next(
                    m["active"]
                    for m in app.monitoring.definitions()
                    if m["monitor_id"] == draft["monitor_id"]
                ),
                "rule_type": draft["rule_type"],
                "worsening_transitions": draft["worsening_transitions"],
                "pinned_metric_version": draft["metric"] + "@" + draft["metric_version"],
                "monitoring_metric_is_observable": app.repo.catalog.metrics[draft["metric"]].get(
                    "horizon", 0
                )
                <= 1,
                "excludes_immature_npl_rule": draft["metric"] != "npl30_4mob",
            }
        )
    if "is_consecutive_deterioration" in first:
        flagged = next((r for r in rows if r["is_consecutive_deterioration"]), {})
        flags.update(
            {
                "comparison_points": len(first["values"]),
                "deteriorating_transitions": sum(
                    d > 0 for d in flagged.get("deltas", []) if d is not None
                ),
                "same_mob_comparison": data.get("comparison_mob")
                == app.repo.catalog.metrics[metric]["horizon"],
                "planted_segment_found": flagged.get("segment_ref"),
                "points_reported": len(first["points"]),
                "deltas_reported": len(first["deltas"]),
                "sample_size_by_point": len(first["n_by_period"]) == len(first["points"]),
            }
        )
    if "early_metric" in first:
        flags.update(
            {
                "npl30_4mob_status": "immature"
                if all(r["npl30_4mob"]["status"] == "IMMATURE_COHORT" for r in rows)
                else "observed",
                "observed_early_metric_present": any(
                    r["early_metric"]["status"] == "AVAILABLE" for r in rows
                ),
                "no_fabricated_observed_mob4": all(r["npl30_4mob"]["value"] is None for r in rows),
                "age_matched_reference": all(r["current_mob"] == r["reference_mob"] for r in rows),
                "maturity_enforced": all(r["early_metric"]["status"] == "AVAILABLE" for r in rows),
                "sample_size_reported": all(
                    r["sample_n"] > 0 and r["comparison_n"] > 0 for r in rows
                ),
            }
        )
    if "partner_id" in first:
        flags.update(
            {
                "partner_id_present": bool(first["partner_id"]),
                "volume_and_quality_reported": all(
                    k in first for k in ["loans", "risk", "applications", "approval_rate"]
                ),
                "drilldown_contains": ",".join(
                    "score_bucket" if f["field"] == "score" else f["field"]
                    for i, f in enumerate(plan["filters"])
                    if f["field"] not in [x["field"] for x in plan["filters"][:i]]
                ),
                "mix_vs_within_method_present": bool(first.get("decomposition", {}).get("method")),
                "causal_claim": not any("no causal" in w.lower() for w in data.get("warnings", [])),
            }
        )
    if result["kind"] == "economic_availability":
        flags.update(
            {
                "economic_status": data["status"].lower(),
                "missing_inputs_present": all(bool(r["missing_inputs"]) for r in rows),
                "no_proxy_profit": all(r["value"] is None for r in rows),
            }
        )
    if static:
        flags.update(
            {
                "same_as_prior_static_ui": __import__(
                    "fastapi.encoders", fromlist=["jsonable_encoder"]
                ).jsonable_encoder(data.get("rows"))
                == static["rows"],
                "same_plan_hash_as_static_ui": data.get("plan_hash") == static["plan_hash"],
                "same_snapshot_as_static_ui": scope_snapshot == static["snapshot_id"],
                "same_sample_as_static_ui": [r["sample_n"] for r in rows]
                == [r["sample_n"] for r in static["rows"]],
            }
        )
    return flags


def _run_scenario(setup, steps):
    if setup["fixture"] != "synthetic_credit_mvp_v1":
        raise ValueError("Unknown source-row fixture")
    with tempfile.TemporaryDirectory(prefix="portfolio-scenario-") as tmp:
        provider = ScriptedPlanner()
        app = Application(Repository(Path(tmp) / "portfolio.sqlite", Catalog()), provider)
        try:
            app.upload(credit_bundle(setup["snapshot"]))
            app.knowledge.refresh()
            aliases = {setup["snapshot"]: app.archive.latest()}
            sid = app.new_session()["id"]
            initial = app.engine.run(Plan(metrics=["npl30_4mob"], mature_only=True))
            frozen = copy.deepcopy(initial)
            # Saved workspace setup is created from actual predicates, not an expected answer.
            if setup["snapshot"] == "S0":
                app.archive.save_segment(
                    "risky_partner_low_score",
                    [
                        {"field": "channel", "op": "eq", "value": "partner"},
                        {"field": "score", "op": "gte", "value": 500},
                        {"field": "score", "op": "lt", "value": 550},
                    ],
                    initial["analysis_id"],
                )
            client = TestClient(create_app(app))
            out = []
            static = None
            for step in steps:
                before = app.session(sid)["plan"]
                kind = step["type"]
                value = step["input"]
                if kind in {"publish_snapshot", "redeliver_snapshot"}:
                    calls = len(provider.payloads)
                    if kind == "publish_snapshot":
                        app.upload(credit_bundle(value))
                        aliases[value] = app.archive.latest()
                    else:
                        app.monitoring.evaluate(aliases[value])
                    feed = client.get("/api/alerts").json()
                    alerts = feed["alerts"]
                    evaluations = feed["evaluations"]
                    breached = [a for a in alerts if a["type"] == "breached"]
                    recovered = [a for a in alerts if a["type"] == "recovered"]
                    ids = [a["id"] for a in alerts]
                    out.append(
                        {
                            "alert_type": alerts[-1]["type"] if alerts else None,
                            "alert_count": len(breached),
                            "evaluation_count_for_S1": sum(
                                e["snapshot_id"] == aliases.get("S1") for e in evaluations
                            ),
                            "ui_alert_visible": bool(alerts),
                            "duplicate_ui_alert_cards": len(ids) - len(set(ids)),
                            "recovery_alert_count": len(recovered),
                            "old_analysis_artifact_unchanged": app.archive.artifact(
                                initial["analysis_id"]
                            )
                            == frozen,
                            "no_llm_monitor_evaluation": calls == len(provider.payloads),
                        }
                    )
                    continue
                if kind == "static_ui_analysis":
                    metric, channel, period = value.split("; ")
                    year, quarter = period.removeprefix("period=").split("-Q")
                    start = (int(quarter) - 1) * 3 + 1
                    end = start + 2
                    plan = Plan(
                        metrics=[metric.split("@")[0]],
                        filters=[{"field": "channel", "op": "eq", "value": channel.split("=")[1]}],
                        period_from=f"{year}-{start:02d}-01",
                        period_to=f"{year}-{end:02d}-01",
                    )
                    response = client.post(
                        "/api/analyze", json={"session_id": sid, "plan": plan.model_dump()}
                    )
                    response.raise_for_status()
                    result = response.json()
                    static = result["analysis"]
                elif kind == "user":
                    proposed = script(value, app, sid)
                    provider.queue.append(proposed)
                    result = app.turn(sid, value)
                    if result["kind"] == "error":
                        raise AssertionError(result)
                    if proposed["kind"] == "monitor_rule" and proposed.get("segment_id"):
                        draft = result["data"]
                        # This script explicitly requests activation; validation runs before activation.
                        active = app.turn(
                            sid,
                            "Активировать указанное проверенное правило",
                            proposal={
                                "kind": "monitor_rule",
                                "action": "activate",
                                "monitor_id": draft["monitor_id"],
                            },
                        )
                        if active["kind"] == "error":
                            raise AssertionError(active)
                else:
                    raise ValueError("Unsupported scenario step " + kind)
                flags = observe(app, sid, result, before, aliases, static)
                if (
                    kind == "user"
                    and proposed["kind"] == "monitor_rule"
                    and proposed.get("segment_id")
                ):
                    draft = result["data"]
                    next(
                        m
                        for m in app.monitoring.definitions()
                        if m["monitor_id"] == draft["monitor_id"]
                    )
                    flags.update(
                        {
                            "metric": draft["metric"] + "@" + draft["metric_version"],
                            "segment": draft["segment"]["id"]
                            + "@"
                            + str(draft["segment"]["version"]),
                            "threshold": draft["threshold"],
                            "min_sample_n": draft["min_n"],
                            "pinned_versions": bool(
                                draft["metric_definition_hash"] and draft["segment"]["version"]
                            ),
                            "no_llm_monitor_evaluation": not any(
                                t.get("kind") == "llm" for t in app.inspect(sid)["traces"]
                            ),
                        }
                    )
                out.append(flags)
            return out
        finally:
            app.checkpoint_conn.close()
            app.repo.db.close()


def run_scenario(setup, steps):
    import os
    from unittest.mock import patch

    with patch.dict(os.environ, {"EDA_MVP_ENABLED": "1"}):
        return _run_scenario(setup, steps)
