"""Durable snapshot-driven, version-pinned monitoring with transition alerts."""

import json
import uuid

from .archive import canonical, digest
from .contracts import Condition, Plan
from .data import month
from .operators import metric_ref, population


class Monitoring:
    def __init__(self, repo, archive):
        self.repo, self.archive = repo, archive
        repo.db.executescript("""
          CREATE TABLE IF NOT EXISTS pinned_monitors(id TEXT PRIMARY KEY, spec TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 0);
          CREATE TABLE IF NOT EXISTS monitor_evaluations(monitor_id TEXT, snapshot_id TEXT, value TEXT NOT NULL, PRIMARY KEY(monitor_id,snapshot_id));
          CREATE TABLE IF NOT EXISTS monitor_states(monitor_id TEXT PRIMARY KEY, status TEXT NOT NULL, revision INTEGER NOT NULL);
          CREATE TABLE IF NOT EXISTS portfolio_alerts(id TEXT PRIMARY KEY, monitor_id TEXT NOT NULL, snapshot_id TEXT NOT NULL, type TEXT NOT NULL, evaluation TEXT NOT NULL, UNIQUE(monitor_id,snapshot_id,type));
        """)
        repo.db.commit()

    def drain(self):
        pending = [
            r[0] for r in self.repo.db.execute("SELECT id FROM snapshot_events WHERE processed=0")
        ]
        pending.sort(key=lambda sid: self.archive.snapshot(sid)["metadata"]["revision"])
        for sid in pending:
            self.evaluate(sid)
            with self.repo.db:
                self.repo.db.execute("UPDATE snapshot_events SET processed=1 WHERE id=?", (sid,))

    def draft(self, plan, request):
        engine = self.archive.engine()
        metric, spec = metric_ref(engine, plan, request.metric)
        predicate = [f.model_dump() for f in request.predicate]
        segment = None
        if request.segment_id:
            if request.segment_version is None:
                raise ValueError("Нужна версия сегмента")
            segment = self.archive.segment(request.segment_id, request.segment_version)
            if predicate and predicate != segment["expression"]:
                raise ValueError("Предикат отличается от сохранённого сегмента")
            predicate = segment["expression"]
        base = plan.model_copy(deep=True)
        base.snapshot_id = None
        base.view = "segments"
        base.metrics = [metric]
        base.rank_metric = None
        base.groups = []
        base.statistics = []
        base.top_n = None
        base.mature_only = True
        base.filters = list(base.filters) + [Condition.model_validate(p) for p in predicate]
        engine.validate(base)
        mid = uuid.uuid4().hex
        value = {
            "monitor_id": mid,
            "name": request.name,
            "plan": base.model_dump(),
            "metric": metric,
            "metric_version": spec["version"],
            "metric_definition_hash": digest(spec),
            "segment": segment,
            "predicate": predicate,
            "min_n": request.min_n,
            "threshold": request.threshold,
            "rule_type": request.rule_type,
            "min_delta": request.min_delta,
            "worsening_transitions": 3,
            "recovery": request.recovery,
            "status": "DRAFT",
        }
        self.repo.db.execute("INSERT INTO pinned_monitors VALUES(?,?,0)", (mid, canonical(value)))
        self.repo.db.commit()
        return value

    def activate(self, mid):
        if not self.repo.db.execute("SELECT 1 FROM pinned_monitors WHERE id=?", (mid,)).fetchone():
            raise ValueError("Черновик мониторинга не найден")
        self.repo.db.execute("UPDATE pinned_monitors SET active=1 WHERE id=?", (mid,))
        self.repo.db.commit()
        self.evaluate(self.archive.latest())
        return {"monitor_id": mid, "status": "ACTIVE"}

    def definitions(self):
        return [
            json.loads(r["spec"]) | {"active": bool(r["active"])}
            for r in self.repo.db.execute("SELECT * FROM pinned_monitors ORDER BY id")
        ]

    def views(self):
        latest, previous = {}, {}
        for evaluation in self.evaluations():
            if not evaluation.get("as_of"):
                metadata = self.archive.snapshot(evaluation["snapshot_id"])["metadata"]
                evaluation = evaluation | {
                    "as_of": metadata["coverage"],
                    "revision": metadata["revision"],
                }
            mid = evaluation["monitor_id"]
            previous[mid] = latest.get(mid)
            latest[mid] = evaluation
        return [
            m
            | {
                "evaluation": latest.get(m["monitor_id"]),
                "previous_evaluation": previous.get(m["monitor_id"]),
                "status": "ACTIVE" if m["active"] else "DRAFT",
            }
            for m in self.definitions()
        ]

    def evaluations(self):
        return [
            json.loads(r["value"])
            for r in self.repo.db.execute("SELECT * FROM monitor_evaluations ORDER BY rowid")
        ]

    def alerts(self):
        return [
            dict(r)
            | {
                "evaluation": json.loads(r["evaluation"]),
                "name": json.loads(
                    self.repo.db.execute(
                        "SELECT spec FROM pinned_monitors WHERE id=?", (r["monitor_id"],)
                    ).fetchone()[0]
                )["name"],
            }
            for r in self.repo.db.execute("SELECT * FROM portfolio_alerts ORDER BY rowid")
        ]

    def evaluate(self, sid):
        with self.repo.lock:
            snapshot = self.archive.snapshot(sid)
            revision = snapshot["metadata"]["revision"]
            for monitor in self.definitions():
                if not monitor["active"]:
                    continue
                mid = monitor["monitor_id"]
                if self.repo.db.execute(
                    "SELECT 1 FROM monitor_evaluations WHERE monitor_id=? AND snapshot_id=?",
                    (mid, sid),
                ).fetchone():
                    continue
                old = self.repo.db.execute(
                    "SELECT * FROM monitor_states WHERE monitor_id=?", (mid,)
                ).fetchone()
                if old and revision < old["revision"]:
                    continue
                engine = self.archive.engine(sid)
                plan = Plan.model_validate(monitor["plan"])
                metric = monitor["metric"]
                spec = engine.c.metrics.get(metric)
                status = "INSUFFICIENT_DATA"
                reason = "METRIC_VERSION_MISMATCH"
                e = {"value": None, "sample": 0, "status": reason}
                periods = []
                if (
                    spec
                    and spec["version"] == monitor["metric_version"]
                    and digest(spec) == monitor["metric_definition_hash"]
                ):
                    try:
                        rows, excluded = population(engine, plan, spec)
                        e = engine.measure(rows, spec, engine.coverage, plan)
                        if rows:
                            origin = engine.c.col("origination_date")
                            periods = sorted({month(row[origin]) for row in rows})
                        quality_ok = snapshot["metadata"].get("quality", {}).get("status") != "PARTIAL"
                        reason = "INSUFFICIENT_SAMPLE_OR_MATURITY" if quality_ok else "DATA_QUALITY_CHANGED"
                        # Missing observations must not disappear and leave a misleading mature value.
                        if (
                            e["status"] == "AVAILABLE"
                            and e["sample"] >= monitor["min_n"]
                            and not excluded.get("MISSING_OBSERVATION")
                            and quality_ok
                        ):
                            if monitor["rule_type"] == "threshold":
                                breached = e["value"] > monitor["threshold"]
                            else:
                                from .mvp_contracts import TrendRequest
                                from .operators import trend

                                result = trend(
                                    engine,
                                    plan,
                                    TrendRequest(
                                        kind="consecutive_deterioration",
                                        metric=metric,
                                        min_n=monitor["min_n"],
                                        min_delta=monitor["min_delta"],
                                    ),
                                )
                                periods = sorted({date for row in result["rows"] for date in row["dates"]})
                                breached = any(
                                    r["is_consecutive_deterioration"] for r in result["rows"]
                                )
                                if not result["rows"] or all(
                                    r["status"] == "INSUFFICIENT_DATA" for r in result["rows"]
                                ):
                                    reason = "INSUFFICIENT_COMPARABLE_POINTS"
                                    breached = None
                            if breached is not None:
                                status = "BREACHED" if breached else "OK"
                                reason = "RULE_EVALUATED"
                    except ValueError as exc:
                        reason = "ANALYSIS_INPUT_UNAVAILABLE"
                        e = {"value": None, "sample": 0, "status": "UNAVAILABLE",
                             "missing_input": str(exc)}
                previous = self.repo.db.execute(
                    """SELECT value FROM monitor_evaluations WHERE monitor_id=?
                       AND json_extract(value, '$.status') IN ('OK','BREACHED')
                       AND json_array_length(value, '$.periods') > 0
                       ORDER BY rowid DESC LIMIT 1""",
                    (mid,),
                ).fetchone()
                baseline = json.loads(previous[0]) if previous else {}
                previous_periods = baseline.get("periods", [])
                change = "UNDETERMINED"
                if status != "INSUFFICIENT_DATA" and periods and previous_periods:
                    if periods[-1] > previous_periods[-1]:
                        change = "NEW_PERIOD"
                    elif periods == previous_periods and (e["value"], e["sample"]) != (baseline["value"], baseline["n"]):
                        change = "HISTORY_REVISED"
                artifact = self.archive.persist(
                    {"monitor_spec": monitor, "snapshot_id": sid},
                    sid,
                    {"metric": metric, "evidence": e, "status": status},
                )
                evaluation = {
                    "monitor_id": mid,
                    "snapshot_id": sid,
                    "as_of": snapshot["metadata"]["coverage"],
                    "revision": revision,
                    "value": e["value"],
                    "n": e["sample"],
                    "status": status,
                    "reason": reason,
                    "analysis_id": artifact["analysis_id"],
                    "metric_version": monitor["metric_version"],
                    "periods": periods,
                    "period_basis": "vintage",
                    "change_type": change,
                }
                with self.repo.db:
                    self.repo.db.execute("BEGIN IMMEDIATE")
                    old = self.repo.db.execute(
                        "SELECT * FROM monitor_states WHERE monitor_id=?", (mid,)
                    ).fetchone()
                    if old and revision < old["revision"]:
                        continue
                    inserted = self.repo.db.execute(
                        "INSERT OR IGNORE INTO monitor_evaluations VALUES(?,?,?)",
                        (mid, sid, canonical(evaluation)),
                    )
                    if not inserted.rowcount:
                        continue
                    prior = old["status"] if old else "OK"
                    alert = None
                    if status == "BREACHED" and prior == "OK":
                        alert = "breached"
                    elif status == "OK" and prior == "BREACHED" and monitor["recovery"]:
                        alert = "recovered"
                    state = prior if status == "INSUFFICIENT_DATA" else status
                    self.repo.db.execute(
                        "INSERT OR REPLACE INTO monitor_states VALUES(?,?,?)",
                        (mid, state, revision),
                    )
                    if alert:
                        aid = digest([mid, sid, alert])
                        self.repo.db.execute(
                            "INSERT INTO portfolio_alerts VALUES(?,?,?,?,?)",
                            (aid, mid, sid, alert, canonical(evaluation)),
                        )
        return self.evaluations()
