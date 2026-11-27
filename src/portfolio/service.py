"""Application boundary shared by the web UI and scenario tests."""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TypedDict

from .result_presentation import analysis_message
from .anomalies import evaluate
from .contracts import MetricsAction, Plan, Rule, validate_request
from .engine import condition_matches
from .knowledge import Knowledge
from .periods import add_month, month
from .provider import GigaProvider, ProviderError
from .sql import SqlTool
from .state import AnalyticalStore, TurnJournal


class TurnState(TypedDict, total=False):
    session_id: str
    message: str
    proposal: dict | None
    completed: bool
    from_model: bool


class Application:
    def __init__(self, repo, provider=None, root=None, clock=None):
        self.repo = repo
        from .archive import SnapshotEngine
        from .monitoring import Monitoring

        self.archive = repo.archive
        self.engine = SnapshotEngine(repo, self.archive)
        self.monitoring = Monitoring(repo, self.archive)
        self.monitoring.drain()
        self.sql = SqlTool(self.engine)
        self.clock = clock or (lambda: datetime.now(UTC))
        self.active_session = None
        self.provider = provider or GigaProvider(self.trace)
        self.knowledge = Knowledge(repo, self.provider, Path(root or Path.cwd()))
        self.store = AnalyticalStore(repo)
        self.ci_method = os.getenv("ANOMALY_CI_METHOD", "student_t_95")
        self.retention_days = int(os.getenv("SESSION_RETENTION_DAYS", "150"))
        self.monitor_results = {}
        self.publication_progress = {}
        self.current_results = {}
        self.responses = {}
        repo.db.executescript("""
            CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY,value TEXT,updated_at TEXT);
            CREATE TABLE IF NOT EXISTS traces(id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT,created_at TEXT,value TEXT);
        """)
        repo.db.commit()
        checkpoint_path = ":memory:" if repo.path == ":memory:" else repo.path + ".checkpoints"
        self.checkpoint_conn = sqlite3.connect(checkpoint_path, check_same_thread=False, timeout=30)
        self.checkpointer = TurnJournal(self.checkpoint_conn)
        self.graph = self.checkpointer  # read-only compatibility inspection view
        self.retention()
        from .analysis_tools import AnalysisTools

        self.analysis_tools = AnalysisTools(self)
        from .preparation import Preparation

        self.preparation = Preparation(repo)
        from .definitions import Definitions

        self.definitions = Definitions(self)

    def trace(self, value):
        self.repo.db.execute(
            "INSERT INTO traces(session_id,created_at,value) VALUES(?,?,?)",
            (
                self.active_session,
                self.clock().isoformat(),
                json.dumps(value, ensure_ascii=False, default=str),
            ),
        )
        self.repo.db.commit()

    def retention(self):
        cutoff = (self.clock() - timedelta(days=self.retention_days)).isoformat()
        with self.repo.lock:
            ids = [
                r["id"]
                for r in self.repo.db.execute(
                    "SELECT id FROM sessions WHERE updated_at<?", (cutoff,)
                )
            ]
            for sid in ids:
                self.clear(sid)
            self.repo.db.execute("DELETE FROM traces WHERE created_at<?", (cutoff,))
            self.repo.db.commit()

    def new_session(self) -> dict:
        with self.repo.lock:
            session = {
                "id": uuid.uuid4().hex,
                "plan": self.engine.overview().model_dump(),
                "history": [],
                "summary": "",
                "sql_context": None,
                "comparison_context": None,
                "anomaly_context": None,
                "revision": 0,
            }
            self._save_session(session)
            analysis = None
            if self.repo.metadata().get("coverage"):
                analysis = self.engine.run(Plan.model_validate(session["plan"]))
                session["snapshot_id"] = analysis["snapshot_id"]
                session["analysis_id"] = analysis["analysis_id"]
                self._save_session(session)
                self.current_results[session["id"]] = analysis
            return session | {"analysis": analysis}

    def analyze(self, sid: str, plan: Plan, expected_revision=None, *, _from_turn=False):
        """Apply a complete UI plan through the same core boundary as dialogue tests."""
        with self.repo.lock:
            session = self.session(sid)
            if expected_revision is not None and session["revision"] != expected_revision:
                raise ValueError("Анализ уже изменился; обновите страницу")
            plan = Plan.model_validate(plan)
            snapshot = plan.snapshot_id or session.get("snapshot_id")
            if snapshot and not plan.snapshot_id:
                frozen_metrics = self.archive.snapshot(snapshot)["catalog"]["metrics"]
                if any(
                    mid not in frozen_metrics and mid in self.repo.catalog.metrics
                    for mid in plan.metrics
                ):
                    self.engine.validate(plan)
                    # A newly registered metric needs a new versioned analytical context.
                    # Explicit historical pins still keep their original metric registry.
                    snapshot = self.archive.current()
            executed = plan.model_copy(update={"snapshot_id": snapshot})
            data = self.engine.run(executed)
            session["plan"] = plan.model_dump()
            session["snapshot_id"] = data["snapshot_id"]
            session["analysis_id"] = data["analysis_id"]
            if not _from_turn:
                session["revision"] += 1
            self._save_session(session)
            self.current_results[sid] = data
            return {
                "kind": "analysis",
                "analysis": data,
                "plan": session["plan"],
                "session_revision": session["revision"],
            }

    def _save_session(self, session):
        self.repo.db.execute(
            "INSERT OR REPLACE INTO sessions VALUES(?,?,?)",
            (session["id"], json.dumps(session, ensure_ascii=False), self.clock().isoformat()),
        )
        self.repo.db.commit()

    def session(self, sid: str):
        row = self.repo.db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        if not row:
            raise ValueError("Диалог не найден или истёк")
        return json.loads(row["value"])

    def sessions(self):
        return [
            {
                "id": r["id"],
                "updated_at": r["updated_at"],
                "messages": len(json.loads(r["value"])["history"]),
            }
            for r in self.repo.db.execute("SELECT * FROM sessions ORDER BY updated_at DESC")
        ]

    def clear(self, sid):
        self.checkpointer.delete_thread(sid)
        self.repo.db.execute("DELETE FROM sessions WHERE id=?", (sid,))
        self.repo.db.execute("DELETE FROM traces WHERE session_id=?", (sid,))
        self.repo.db.commit()
        self.current_results.pop(sid, None)

    def inspect(self, sid):
        session = self.session(sid)
        traces = [
            json.loads(r["value"]) | {"at": r["created_at"]}
            for r in self.repo.db.execute(
                "SELECT * FROM traces WHERE session_id=? ORDER BY id DESC LIMIT 100", (sid,)
            )
        ]
        return {
            "session": session,
            "traces": traces,
            "retention_days": self.retention_days,
            "definitions": {
                "monitors": self.repo.objects("monitor"),
                "rules": self.repo.objects("rule"),
            },
        }

    def _payload(self, sid, message):
        session = self.session(sid)
        history = session["history"]
        cursor = session.get("summarized_count", 0)
        if len(history) - cursor > 16:
            try:
                summary = self.provider.summarize(
                    [{"role": "summary", "content": session["summary"]}, *history[cursor:-8]]
                )
                session["summary"] = summary
                cursor = session["summarized_count"] = len(history) - 8
                self._save_session(session)
            except ProviderError:
                raise ProviderError("Не удалось суммаризировать историю; анализ сохранён")
        # Full transcript remains within its 150-day lifecycle; only prompt history is shortened.
        history = history[cursor:]
        plan = Plan.model_validate(session["plan"])
        current = self.current_results.get(sid)
        preview = None
        if current:
            last = max((r["period"] for r in current["rows"]), default=None)
            preview = {
                "total_groups": sum(row["period"] == last for row in current["rows"]),
                "preview_limit": 20,
                "rows": [
                    {key: value for key, value in row.items() if not key.startswith("_")}
                    | {
                        "_status": {
                            key: evidence["status"]
                            for key, evidence in row.get("_evidence", {}).items()
                            if evidence["status"] != "AVAILABLE"
                        }
                    }
                    for row in current["rows"]
                    if row["period"] == last
                ][:20],
                "changes": current.get("changes", [])[:10],
                "total_changes": len(current.get("changes", [])),
            }
        self.knowledge.ensure_ready()
        planning_knowledge = self.knowledge.planning_context(message)
        self.trace({"kind": "planning_knowledge", "query": message, "cards": planning_knowledge})
        sql_context = session.get("sql_context")
        from .evidence import preview as evidence_preview

        operator_result = (
            evidence_preview(self.archive.artifact(session["last_artifact_id"]))
            if session.get("last_artifact_id")
            else None
        )
        segment_result = (
            evidence_preview(self.archive.artifact(session["segment_artifact_id"]))
            if session.get("segment_artifact_id")
            and session.get("segment_artifact_id") != session.get("last_artifact_id")
            else None
        )
        return {
            "message": message,
            "last_artifact": (
                {
                    key: value
                    for key, value in self.archive.artifact(session["last_artifact_id"]).items()
                    if key in {"analysis_id", "metric", "snapshot_id", "status"}
                }
                if session.get("last_artifact_id")
                else None
            ),
            "pinned_monitors": self.monitoring.definitions(),
            "operator_artifacts": session.get("operator_artifacts", {}),
            "operator_result": operator_result,
            "segment_result": segment_result,
            "segment_artifact_id": session.get("segment_artifact_id"),
            "saved_segments": [
                {"id": s["id"], "version": s["version"]} for s in self.archive.segments()
            ],
            "planning_knowledge": planning_knowledge,
            "last_operation": session.get("last_kind"),
            "pending_clarification": session["history"][-2:]
            if session.get("last_kind") == "reply"
            else None,
            "accepted_plan": session["plan"],
            "history": history,
            "summary": session["summary"],
            "sql_context": sql_context,
            "anomaly_context": (
                session["anomaly_context"]
                | {
                    "report": session["anomaly_context"]["report"]
                    | {
                        "rows": sorted(
                            session["anomaly_context"]["report"].get("rows", []),
                            key=lambda row: row["flag"] is not True,
                        )[:20],
                        "total_groups": len(session["anomaly_context"]["report"].get("rows", [])),
                    }
                }
            )
            if session.get("anomaly_context")
            else None,
            "comparison_context": (
                session["comparison_context"]
                | {"rows": session["comparison_context"].get("rows", [])[:20]}
            )
            if session.get("comparison_context")
            else None,
            "current_result": preview,
            "coverage": self.archive.snapshot(plan.snapshot_id or session.get("snapshot_id"))[
                "metadata"
            ]
            if (plan.snapshot_id or session.get("snapshot_id"))
            else self.repo.metadata(),
            "catalog": self.repo.catalog.public(),
            "field_values": {
                name: {"values": spec["values"][:20], "total": len(spec["values"])}
                for name, spec in self.engine.controls()["fields"].items()
                if "values" in spec
            },
            "sql_schema": {
                scope: (
                    SqlTool(self.archive.engine(plan.snapshot_id or session["snapshot_id"]))
                    if (plan.snapshot_id or session.get("snapshot_id"))
                    else self.sql
                ).schema(plan, scope)
                for scope in ["current", "custom"]
            },
            "monitors": [
                item
                | {
                    "value": item["value"]
                    | {
                        "baseline": {
                            key: value
                            for key, value in (item["value"].get("baseline") or {}).items()
                            if key != "rows"
                        }
                    }
                }
                for item in self.repo.objects("monitor")
            ],
            "rules": self.repo.objects("rule"),
        }

    def _plan(self, state):
        if state.get("proposal") is not None:
            proposed = validate_request(state["proposal"])
        else:
            payload = self._payload(state["session_id"], state["message"])
            proposed = self.provider.propose(payload)
            if proposed.kind == "analysis":
                try:
                    self.apply(Plan.model_validate(payload["accepted_plan"]), proposed.actions)
                except ValueError as exc:
                    self.trace(
                        {
                            "kind": "proposal_rejected",
                            "proposal": proposed.model_dump(),
                            "error": str(exc),
                        }
                    )
                    proposed = self.provider.propose(
                        payload
                        | {
                            "rejected_proposal": proposed.model_dump(),
                            "validation_error": str(exc),
                            "instruction": "Исправь предложение согласно ошибке, сохранив исходный запрос пользователя.",
                        }
                    )
        return {"proposal": proposed.model_dump()}

    def _execute(self, state):
        request = validate_request(state["proposal"])
        if (
            state.get("from_model")
            and request.kind == "monitor_rule"
            and request.action == "activate"
        ):
            raise ValueError(
                "Активация мониторинга выполняется отдельной кнопкой после проверки черновика"
            )
        try:
            result = self._dispatch(state["session_id"], request)
        except ValueError as exc:
            self.trace(
                {
                    "kind": "tool",
                    "stage": request.kind,
                    "status": "failed",
                    "arguments": request.model_dump(),
                    "error": str(exc),
                }
            )
            if not state.get("from_model") or request.kind != "sql":
                raise
            payload = self._payload(state["session_id"], state["message"])
            corrected = self.provider.propose(
                payload
                | {
                    "rejected_proposal": request.model_dump(),
                    "validation_error": str(exc),
                    "instruction": "Исправь SQL согласно ошибке, сохранив исходный вопрос и выборку. SQL одной строкой, без буквальных escape-последовательностей.",
                }
            )
            if corrected.kind != "sql":
                raise ValueError("Исправление SQL должно сохранять инструмент sql")
            result = self._dispatch(state["session_id"], corrected)
        self.responses[state["session_id"]] = result
        return {"completed": True}

    def turn(self, sid: str, message: str, proposal: dict | None = None, expected_revision=None):
        if not message.strip() or len(message) > 6000:
            raise ValueError("Сообщение пустое или слишком длинное")
        with self.repo.lock:
            self.retention()
            session = self.session(sid)
            if expected_revision is not None and expected_revision != session["revision"]:
                raise ValueError("Анализ уже изменился: обновите страницу")
            self.active_session = sid
            started = time.monotonic()
            first_trace = self.repo.db.execute("SELECT COALESCE(MAX(id),0) FROM traces").fetchone()[
                0
            ]
            analysis_seconds = 0.0
            execution_trace_id = None
            try:
                state = {
                    "session_id": sid,
                    "message": message,
                    "proposal": proposal,
                    "completed": False,
                    "from_model": proposal is None,
                }
                state.update(self._plan(state))
                execution_trace_id = self.repo.db.execute(
                    "SELECT COALESCE(MAX(id),0) FROM traces"
                ).fetchone()[0]
                execution_started = time.monotonic()
                try:
                    state.update(self._execute(state))
                finally:
                    analysis_seconds = time.monotonic() - execution_started
                self.checkpointer.record(sid, {"completed": True})
                response = self.responses.pop(sid)
                status = "success"
            except (ValueError, ProviderError, TypeError) as exc:
                response = {"kind": "error", "message": str(exc)}
                status = "rejected"
            finally:
                self.active_session = None
            session = self.session(sid)
            # Conversation text is retained within the session; no separate result archive.
            session["history"].extend(
                [
                    {"role": "user", "content": message},
                    {"role": "assistant", "content": response.get("message", response["kind"])},
                ]
            )
            session["last_kind"] = response["kind"]
            session["revision"] += 1
            self._save_session(session)
            elapsed = round(time.monotonic() - started, 3)
            llm_calls = []
            for trace_id, raw in self.repo.db.execute(
                "SELECT id,value FROM traces WHERE id>? AND session_id=?", (first_trace, sid)
            ):
                event = json.loads(raw)
                if event.get("kind") == "llm" or (
                    event.get("kind") == "llm_error" and not event.get("usage_recorded")
                ):
                    llm_calls.append(event)
                    if execution_trace_id is not None and trace_id > execution_trace_id:
                        analysis_seconds -= event.get("seconds", 0)
            analysis_seconds = round(max(0, analysis_seconds), 3)
            self.active_session = sid
            self.trace(
                {
                    "kind": "turn",
                    "status": status,
                    "seconds": elapsed,
                    "analysis_seconds": round(analysis_seconds, 3),
                    "error": response.get("message") if status == "rejected" else None,
                }
            )
            self.active_session = None
            total = sum((e.get("usage") or {}).get("total_tokens", 0) for e in llm_calls)
            response["usage"] = {
                "total_tokens": total if llm_calls else None,
                "partial": any(e.get("usage") is None for e in llm_calls),
                "model_calls": len(llm_calls),
                "timing": {
                    "total_seconds": elapsed,
                    "model_seconds": round(sum(event.get("seconds", 0) for event in llm_calls), 3),
                    "analysis_seconds": round(analysis_seconds, 3),
                },
            }
            if total > int(os.getenv("BUDGET", "16384")):
                response["usage_warning"] = (
                    f"Расход запроса {total} токенов превысил мягкий бюджет."
                )
            return response | {
                "session_id": sid,
                "session_revision": session["revision"],
                "plan": session["plan"],
            }

    def apply(self, plan: Plan, actions, *, engine=None) -> Plan:
        engine = engine or self.engine
        new = plan.model_copy(deep=True)
        for action in actions:
            if action.type == "view":
                if new.view != action.view:
                    new.period_from = new.period_to = None
                new.view = action.view
            elif action.type == "metrics":
                new.metrics = (
                    action.ids
                    if action.mode == "replace"
                    else list(dict.fromkeys(new.metrics + action.ids))
                    if action.mode == "add"
                    else [mid for mid in new.metrics if mid not in action.ids]
                )
            elif action.type == "filter":
                if any(c.field != action.field for c in action.conditions):
                    raise ValueError("Условия фильтра относятся к другому полю")
                new.filters = [f for f in new.filters if f.field != action.field]
                if action.mode == "set":
                    if not action.conditions:
                        raise ValueError("Укажите условие фильтра")
                    new.filters.extend(action.conditions)
            elif action.type == "group":
                if action.mode == "replace":
                    new.groups = action.groups
                elif action.mode == "remove":
                    new.groups = [g for g in new.groups if g.field not in action.fields]
                else:
                    replaced = {g.field for g in action.groups}
                    new.groups = [g for g in new.groups if g.field not in replaced] + action.groups
            elif action.type == "window":
                new.period_from, new.period_to = action.period_from, action.period_to
                if action.last_months:
                    if new.view == "segments":
                        engine._load()
                        origins = [
                            month(r[engine.c.col("origination_date")])
                            for r in engine.selected(new)
                        ]
                        latest = max(origins, default=None)
                    else:
                        dates = engine.run(new)["rows"]
                        latest = max((r["period"] for r in dates), default=None)
                    if latest:
                        new.period_from, new.period_to = (
                            add_month(latest, 1 - action.last_months),
                            latest,
                        )
            elif action.type == "statistics":
                new.statistics = action.statistics
            elif action.type == "options":
                for key, value in action.model_dump(exclude={"type", "clear_top_n"}).items():
                    if value is not None:
                        setattr(new, key, value)
                if action.clear_top_n:
                    new.top_n = None
                    if new.view != "segments":
                        new.rank_metric = new.rank_date = None
        # Validate complete batch before any accepted-state or definition mutation.
        new = Plan.model_validate(new.model_dump())
        engine.validate(new)
        return new

    def _dispatch(self, sid, request):
        from .mvp_contracts import MVP_REQUESTS

        if request.kind in MVP_REQUESTS:
            from .mvp_service import dispatch

            return dispatch(self, sid, request)
        session = self.session(sid)
        plan = Plan.model_validate(session["plan"])
        payload = request.model_dump()
        self.trace(
            {"kind": "tool", "stage": request.kind, "arguments": payload, "status": "started"}
        )
        adjustments = (
            getattr(request, "actions", []) if request.kind in {"anomaly", "comparison"} else []
        )
        if adjustments:
            plan = self.apply(plan, adjustments)
        if request.kind == "reply":
            result = {"kind": "reply", "message": request.message}
        elif request.kind == "analysis":
            new = self.apply(plan, request.actions)
            if not request.actions:
                new.snapshot_id = None  # explicit refresh of the accepted slots
            executed = new.model_copy(
                update={
                    "snapshot_id": (new.snapshot_id or session.get("snapshot_id"))
                    if request.actions
                    else None
                }
            )
            analysis = self.engine.run(executed)
            result_catalog = self.archive.engine(analysis["snapshot_id"]).c
            message = analysis_message(analysis, plan.model_dump(), result_catalog)
            session["plan"] = new.model_dump()
            session["snapshot_id"] = analysis["snapshot_id"]
            session["analysis_id"] = analysis["analysis_id"]
            self._save_session(session)
            self.current_results[sid] = analysis
            result = {
                "kind": "analysis",
                "analysis": analysis,
                "message": message,
            }
        elif request.kind == "sql":
            snapshot = plan.snapshot_id or session.get("snapshot_id")
            sql_tool = SqlTool(self.archive.engine(snapshot)) if snapshot else self.sql
            data = sql_tool.run(request.sql, plan, request.scope)
            if snapshot:
                data["snapshot_id"] = snapshot
            session["sql_context"] = payload | {
                "columns": data["columns"],
                "rows": data["rows"][:20],
            }
            self._save_session(session)
            result = {"kind": "sql", "data": data, "message": request.explanation}
        elif request.kind == "knowledge":
            self.knowledge.refresh()
            docs = self.knowledge.search(request.query, as_of=request.as_of)
            result = {
                "kind": "knowledge",
                "sources": docs,
                "message": self.provider.explain(request.query, docs),
            }
        elif request.kind == "comparison":
            data = self.compare(plan, request)
            session["comparison_context"] = data
            self._save_session(session)
            result = {
                "kind": "comparison",
                "data": data,
                "message": f"Сравнение {data['from']} → {data['to']}; {len(data['rows'])} групп.",
            }
        elif request.kind == "monitor":
            result = self._monitor(sid, session, plan, request)
        elif request.kind == "anomaly":
            if (
                request.rule is None
                and request.action in {"run", "save_rule"}
                and session.get("anomaly_context")
            ):
                request = request.model_copy(
                    update={"rule": Rule.model_validate(session["anomaly_context"]["rule"])}
                )
            result = self._anomaly(plan, request)
            if "report" in result:
                session["anomaly_context"] = {
                    "rule": result["report"]["rule"],
                    "report": result["report"],
                }
                self._save_session(session)
        else:
            raise ValueError("Неподдерживаемая операция")
        if adjustments:
            analysis = self.engine.run(plan)
            session["plan"] = plan.model_dump()
            self._save_session(session)
            self.current_results[sid] = analysis
        self.trace({"kind": "tool", "stage": request.kind, "status": "success", "result": result})
        return result

    def compare(self, plan, request, *, engine=None):
        """Endpoint comparisons preserve the main analysis and its population."""
        engine = engine or self.engine
        if plan.view == "segments":
            raise ValueError("Для сравнения дат переключитесь на винтажи или календарную динамику")
        copy = plan.model_copy(deep=True)
        copy.min_sample, copy.top_n = 0, None
        metrics = list(dict.fromkeys(request.metrics or plan.metrics))
        if not metrics or any(mid not in engine.c.metrics for mid in metrics):
            raise ValueError("Для сравнения нужны зарегистрированные метрики")
        copy.metrics = list(dict.fromkeys(copy.metrics + metrics))
        data = engine.run(copy)
        dates = sorted({row["period"] for row in data["rows"]})
        if not dates:
            raise ValueError("Нет наблюдений для сравнения")
        end, start = dates[-1], add_month(dates[-1], -request.months_back)
        rank = request.rank_metric or metrics[0]
        if rank not in metrics:
            raise ValueError("Укажите метрику ранжирования из сравниваемого набора")
        endpoints = {}
        for row in data["rows"]:
            if row["period"] in {start, end}:
                key = tuple(row[g.field] for g in plan.groups)
                endpoints.setdefault(key, {})[row["period"]] = row
        rows = []
        for key, points in endpoints.items():
            left, right = points.get(start), points.get(end)
            entry = {g.field: v for g, v in zip(plan.groups, key)}
            ok = left is not None and right is not None
            for mid in metrics:
                a = left["_evidence"][mid] if left else None
                b = right["_evidence"][mid] if right else None
                valid = (
                    a
                    and b
                    and all(
                        e["status"] == "AVAILABLE"
                        and e["value"] is not None
                        and e["sample"] >= request.min_sample
                        for e in [a, b]
                    )
                )
                value = b["value"] - a["value"] if valid else None
                if request.relative:
                    value = value / a["value"] if valid and a["value"] > 0 else None
                entry[mid] = value
                entry[mid + ":start"] = a["value"] if a else None
                entry[mid + ":end"] = b["value"] if b else None
                entry[mid + ":sample_start"] = a["sample"] if a else None
                entry[mid + ":sample_end"] = b["sample"] if b else None
                ok = ok and value is not None
            entry["status"] = "AVAILABLE" if ok else "INSUFFICIENT_DATA"
            rows.append(entry)
        for condition in request.conditions:
            if condition.field not in metrics:
                raise ValueError("Условие сравнения должно ссылаться на сравниваемую метрику")
        rows = [
            row
            for row in rows
            if all(condition_matches(row.get(c.field), c.op, c.value) for c in request.conditions)
        ]
        rows.sort(
            key=lambda row: (row[rank] is None, -(row[rank] or 0), json.dumps(row, sort_keys=True))
        )
        columns = [
            {
                "id": g.field,
                "title": engine.c.field(g.field, "applications" if g.field == engine.c.col("decision", "applications") else "loans")[1].get("title", g.field),
                "unit": "category",
            }
            for g in plan.groups
        ]
        for mid in metrics:
            spec = engine.c.metrics[mid]
            columns.extend(
                [
                    {
                        "id": mid + suffix,
                        "title": title + " · " + spec["title"],
                        "unit": spec["unit"],
                    }
                    for suffix, title in [(":start", "Начало"), (":end", "Конец")]
                ]
            )
            columns.append(
                {
                    "id": mid,
                    "title": "Изменение · " + spec["title"],
                    "unit": "ratio"
                    if request.relative
                    else "percentage_points"
                    if spec["unit"] == "ratio"
                    else spec["unit"],
                }
            )
            columns.extend(
                [
                    {"id": mid + suffix, "title": title, "unit": "count"}
                    for suffix, title in [
                        (":sample_start", "База в начале"),
                        (":sample_end", "База в конце"),
                    ]
                ]
            )
        columns.append({"id": "status", "title": "Статус", "unit": "category"})
        return {
            "columns": columns,
            "rows": rows,
            "from": start,
            "to": end,
            "plan": plan.model_dump(),
            "request": request.model_dump(),
            "coverage": data["coverage"],
            "revision": data["revision"],
        }

    def _monitor(self, sid, session, plan, request):
        ns = ("portfolio", "monitor")
        if request.action in {"save", "update"}:
            if request.action == "save" and self.store.get(ns, request.name) is not None:
                raise ValueError("Мониторинг с таким именем уже существует; выберите другое имя")
            if request.action == "update":
                existing = self.repo.get("monitor", request.name)["value"]
                plan = Plan.model_validate(existing["plan"])
            if request.metrics is not None and not (
                request.metric_operation == "replace" and set(request.metrics) == set(plan.metrics)
            ):
                plan = self.apply(
                    plan,
                    [
                        MetricsAction(
                            type="metrics", mode=request.metric_operation, ids=request.metrics
                        )
                    ],
                )
            view_plan = (Plan.model_validate(existing.get("view_plan", existing["plan"]))
                         if request.action == "update" else plan.model_copy(deep=True))
            view_plan.metrics = list(plan.metrics)
            view_plan.snapshot_id = None
            saved = plan.model_copy(deep=True)
            saved.snapshot_id = None  # rolling saved view; baseline result stays immutable
            if saved.view == "calendar":
                saved.period_from = saved.period_to = None
            baseline_result = self.engine.run(saved)  # Validate before saving.
            chart_metrics = request.chart_metrics
            if chart_metrics is not None and not set(chart_metrics) <= {c["id"] for c in baseline_result["columns"]}:
                raise ValueError("Выбрана неизвестная серия графика")
            last_period = max((row["period"] for row in baseline_result["rows"]), default=None)
            baseline = (
                existing.get("baseline")
                if request.action == "update"
                else {
                    "comment": request.comment,
                    "recorded_at": self.clock().isoformat(),
                    "snapshot_id": baseline_result["snapshot_id"],
                    "analysis_id": baseline_result["analysis_id"],
                    "revision": baseline_result["revision"],
                    "coverage": baseline_result["coverage"],
                    "period": last_period,
                    "rows": [
                        row for row in baseline_result["rows"] if row["period"] == last_period
                    ],
                    "metric_versions": {
                        m: self.repo.catalog.metrics[m]["version"] for m in saved.metrics
                    },
                }
            )
            self.store.put(
                ns,
                request.name,
                {
                    "plan": saved.model_dump(),
                    "view_plan": view_plan.model_dump(),
                    "chart_metrics": chart_metrics if chart_metrics is not None else (existing.get("chart_metrics") if request.action == "update" else None),
                    "baseline": baseline,
                    "metric_versions": {
                        m: self.repo.catalog.metrics[m]["version"] for m in saved.metrics
                    },
                },
            )
            self.recalculate()
        elif request.action == "open":
            record = self.store.get(ns, request.name)
            if record is None:
                raise ValueError("Мониторинг не найден")
            saved = Plan.model_validate(record.value.get("view_plan", record.value["plan"]))
            analysis = self.engine.run(saved)
            session["plan"] = saved.model_dump()
            session["snapshot_id"] = analysis["snapshot_id"]
            session["analysis_id"] = analysis["analysis_id"]
            self._save_session(session)
            self.current_results[sid] = analysis
            return {"kind": "analysis", "analysis": analysis, "message": request.name, "chart_metrics": record.value.get("chart_metrics")}
        elif request.action == "delete":
            self.repo.get("monitor", request.name)  # Reject unknown targets before audit cleanup.
            self.store.put(ns, request.name, None)
            self.monitor_results.pop(request.name, None)
            # Keep audit metadata, remove diagnostic copies of the deleted object.
            for row in self.repo.db.execute("SELECT id,value FROM traces").fetchall():
                if request.name in row["value"]:
                    event = json.loads(row["value"])
                    metadata = {
                        key: event[key]
                        for key in (
                            "kind",
                            "stage",
                            "status",
                            "model",
                            "usage",
                            "seconds",
                            "error_type",
                        )
                        if key in event
                    }
                    metadata["redacted"] = "monitor_deleted"
                    self.repo.db.execute(
                        "UPDATE traces SET value=? WHERE id=?",
                        (json.dumps(metadata, ensure_ascii=False), row["id"]),
                    )
            self.repo.db.commit()
        elif request.action == "recalculate":
            self.recalculate()
        return {"kind": "monitor", "monitors": self.monitors(), "message": "Мониторинги обновлены."}

    def recalculate(self):
        for item in self.repo.objects("monitor"):
            try:
                definition = item["value"]
                for mid, version in definition["metric_versions"].items():
                    if self.repo.catalog.metrics[mid]["version"] != version:
                        raise ValueError("Версия метрики несовместима с мониторингом")
                current_plan = Plan.model_validate(definition["plan"])
                current_plan.snapshot_id = None
                data = self.engine.run(current_plan)
                self.monitor_results[item["name"]] = {"status": "AVAILABLE", "analysis": data}
            except (ValueError, KeyError) as exc:
                self.monitor_results[item["name"]] = {"status": "UNAVAILABLE", "reason": str(exc)}

    def monitors(self):
        from .monitor_comparison import compare_saved_view

        return [
            item
            | {
                "evaluation": self.monitor_results.get(item["name"], {"status": "NOT_EVALUATED"}),
                "comparison": compare_saved_view(
                    item["value"], self.monitor_results.get(item["name"], {}), item["name"]
                ),
            }
            for item in self.repo.objects("monitor")
        ]

    def publish_preparation(self, build_id):
        with self.repo.lock:
            self.publication_progress[build_id] = "publishing"
            try:
                return self._publish_preparation(build_id)
            finally:
                self.publication_progress.pop(build_id, None)

    def _publish_preparation(self, build_id):
        self.preparation.require_attached_build(build_id)
        catalog = self.preparation.publication_catalog(build_id)
        metadata = self.repo.metadata()
        if (metadata.get("quality", {}).get("build_id") == build_id
                and catalog.data == self.repo.catalog.data):
            self.publication_progress[build_id] = "monitoring"
            # The current immutable build is already installed. Resume pending
            # events, but do not parse and replace all facts a second time.
            if any(item["name"] not in self.monitor_results for item in self.repo.objects("monitor")):
                self.recalculate()
            self.monitoring.drain()
            return metadata | {"monitors": self.monitors(), "already_published": True}
        return self.upload(
            self.preparation.publication_bundle(build_id),
            replace=True, quality=self.preparation.publication_quality(build_id),
            catalog=catalog, publication_id=build_id,
        )

    def upload(self, content, *, replace=False, quality=None, catalog=None, publication_id=None):
        with self.repo.lock:
            metadata = self.repo.upload(content, replace=replace, quality=quality, catalog=catalog)
            self.engine.c = self.repo.catalog
            if publication_id is not None:
                self.publication_progress[publication_id] = "monitoring"
                self.monitor_results.clear()
            self.recalculate()
            self.monitoring.drain()
            self.current_results.clear()
            return metadata | {"monitors": self.monitors()}

    def _anomaly(self, plan, request):
        if request.action == "list_rules":
            return {
                "kind": "anomaly",
                "rules": self.repo.objects("rule"),
                "message": "Сохранённые правила",
            }
        if request.action == "check_monitors":
            reports = []
            for monitor in self.repo.objects("monitor"):
                for item in self.repo.objects("rule"):
                    selected = Plan.model_validate(monitor["value"]["plan"])
                    definition = item["value"]
                    rule = Rule.model_validate(definition.get("condition", definition))
                    try:
                        spec = self.repo.catalog.metrics.get(rule.metric)
                        if (
                            not spec
                            or definition.get("metric_version", spec["version"]) != spec["version"]
                        ):
                            raise ValueError("Версия метрики несовместима с правилом")
                        if rule.metric not in selected.metrics:
                            selected.metrics.append(rule.metric)
                        report = evaluate(self.engine, selected, rule, self.ci_method)
                    except ValueError as exc:
                        report = {"rows": [], "rule": rule.model_dump(), "reason": str(exc)}
                    reports.append(
                        {"monitor": monitor["name"], "rule": item["name"], "report": report}
                    )
            return {
                "kind": "anomaly",
                "reports": reports,
                "message": "Проверены сохранённые правила.",
            }
        if request.rule is None:
            raise ValueError("Нужно точное условие аномалии")
        # Run first so unsupported rules cannot silently become saved definitions.
        report = evaluate(self.engine, plan, request.rule, self.ci_method)
        if request.action == "save_rule":
            self.store.put(
                ("portfolio", "rule"),
                request.name,
                {
                    "condition": request.rule.model_dump(),
                    "metric_version": self.repo.catalog.metrics[request.rule.metric]["version"],
                },
            )
        return {"kind": "anomaly", "report": report, "message": "Проверка аномалий завершена."}
