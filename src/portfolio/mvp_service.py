"""Application adapter for new typed capabilities; all callers share this path."""

from .analysis_tools import AnalysisToolCall
from .archive import canonical
from .contracts import Condition, Plan


def dispatch(app, sid, request):
    session = app.session(sid)
    plan = Plan.model_validate(session["plan"])
    snapshot = (
        getattr(request, "snapshot_id", None)
        or plan.snapshot_id
        or session.get("snapshot_id")
        or app.archive.latest()
    )
    if request.kind in {
        "sample",
        "discover_segments",
        "consecutive_deterioration",
        "early_warning",
        "partner_diagnostics",
        "economic_availability",
    }:
        result = app.analysis_tools.run(
            AnalysisToolCall(plan=plan, operation=request, snapshot_id=snapshot)
        )
        data = result["data"]
        plan = Plan.model_validate(result["plan"])
    elif request.kind == "segment":
        if request.action == "list":
            return {
                "kind": "segment",
                "data": {"rows": app.archive.segments()},
                "message": "Сохранённые версии сегментов.",
            }
        if request.action == "open_saved":
            saved = app.archive.segment(request.name, request.version)
            source = app.archive.artifact(saved["source_analysis_id"])
            base = Plan.model_validate(source["provenance"]["plan"]["base_plan"])
            base.snapshot_id = source["snapshot_id"]
            base.metrics = [source["metric"]]
            base.rank_metric = None
            base.mature_only = True
            base.filters = [Condition.model_validate(f) for f in saved["expression"]]
            return app.analyze(sid, base, _from_turn=True)
        artifact = app.archive.artifact(request.analysis_id)
        if request.row >= len(artifact.get("rows", [])):
            raise ValueError("Строка анализа не найдена")
        row = artifact["rows"][request.row]
        if request.action == "evidence":
            return {
                "kind": "segment",
                "data": artifact,
                "message": "Точные сохранённые свидетельства.",
            }
        predicate = row.get("predicate")
        if not predicate:
            raise ValueError("У строки нет канонического предиката")
        base = Plan.model_validate(artifact["provenance"]["plan"]["base_plan"])
        if request.action == "drill_down":
            base.snapshot_id = artifact["snapshot_id"]
            base.metrics = [artifact["metric"]]
            base.rank_metric = None
            base.mature_only = True
            base.filters += [Condition.model_validate(f) for f in predicate]
            return app.analyze(sid, base, _from_turn=True)
        selected = {canonical(f): f for f in [*[x.model_dump() for x in base.filters], *predicate]}
        saved = app.archive.save_segment(request.name, list(selected.values()), request.analysis_id)
        from .mvp_contracts import MonitorRuleRequest

        draft = app.monitoring.draft(
            base,
            MonitorRuleRequest(
                kind="monitor_rule",
                action="draft",
                name=request.name,
                metric=artifact["metric"],
                segment_id=saved["id"],
                segment_version=saved["version"],
            ),
        )
        return {
            "kind": "segment",
            "data": saved | {"monitor_draft": draft},
            "message": "Сегмент сохранён. Монитор — черновик, требуется явная активация.",
        }
    elif request.kind == "monitor_rule":
        if request.action == "draft":
            data = app.monitoring.draft(plan, request)
        elif request.action == "activate":
            data = app.monitoring.activate(request.monitor_id)
        else:
            data = {"monitors": app.monitoring.definitions(), "alerts": app.monitoring.alerts()}
        return {
            "kind": "monitor_rule",
            "data": data,
            "message": "Мониторинг: " + data.get("status", "список"),
        }
    else:
        raise ValueError("Неизвестная MVP операция")
    # Persist only cheap artifact references. Full result never becomes semantic memory.
    session["last_artifact_id"] = data["analysis_id"]
    if request.kind != "sample" and getattr(request, "snapshot_id", None):
        session["snapshot_id"] = snapshot
    session.setdefault("operator_artifacts", {})[request.kind] = data["analysis_id"]
    if any(row.get("predicate") for row in data.get("rows", [])):
        session["segment_artifact_id"] = data["analysis_id"]
    if request.kind != "sample" and getattr(request, "actions", None):
        session["plan"] = plan.model_dump()
    app._save_session(session)
    return {
        "kind": request.kind,
        "data": data,
        "message": "Расчёт выполнен по snapshot "
        + snapshot[:12]
        + ". Связь описательная, не причинная.",
    }
