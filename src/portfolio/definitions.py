"""Versioned definitions built from registered calculations, never executable text."""

from copy import deepcopy
from typing import Annotated, Literal, cast

from pydantic import Field, TypeAdapter

from .archive import FrozenRepository
from .config import Catalog
from .contracts import Condition, Group, Plan, Strict
from .analysis_tools import AnalysisToolCall
from .engine import Engine
from .identity import canonical, digest


class MetricDraft(Strict):
    kind: Literal["metric"]
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,59}$")
    title: str = Field(min_length=1, max_length=120)
    template_id: str
    threshold: int | None = Field(default=None, ge=1, le=3650)
    horizon: int | None = Field(default=None, ge=1, le=60)


class PartitionDraft(Strict):
    kind: Literal["partition"]
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,59}$")
    title: str = Field(min_length=1, max_length=120)
    group: Group


class SegmentDraft(Strict):
    kind: Literal["segment"]
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,59}$")
    title: str = Field(min_length=1, max_length=120)
    predicate: list[Condition] = Field(min_length=1, max_length=30)


class AnalyticDraft(Strict):
    kind: Literal["analytic"]
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,59}$")
    title: str = Field(min_length=1, max_length=120)
    call: AnalysisToolCall


DraftTypes = MetricDraft | PartitionDraft | SegmentDraft | AnalyticDraft
DefinitionDraft = Annotated[DraftTypes, Field(discriminator="kind")]


class ApplyInput(Strict):
    session_id: str
    plan: Plan
    revision: int | None = None


class PreviewInput(Strict):
    snapshot_id: str | None = None
    plan: Plan


class PublishInput(Strict):
    preview_id: str


class Definitions:
    def __init__(self, app):
        self.app, self.repo = app, app.repo
        for table in ("definition_drafts", "definition_previews", "definition_versions"):
            self.repo.db.execute(f"CREATE TABLE IF NOT EXISTS {table}(id TEXT PRIMARY KEY,value TEXT NOT NULL)")
            for operation in ("UPDATE", "DELETE"):
                self.repo.db.execute(
                    f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{operation} BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT, 'immutable definition'); END"
                )
        self.repo.db.commit()

    def _get(self, table, identifier):
        import json
        row = self.repo.db.execute(f"SELECT value FROM {table} WHERE id=?", (identifier,)).fetchone()
        if not row:
            raise ValueError("Определение или предпросмотр не найден")
        return json.loads(row[0])

    def _put(self, table, value):
        identifier = digest(value)
        self.repo.db.execute(f"INSERT OR IGNORE INTO {table} VALUES(?,?)", (identifier, canonical(value)))
        return {"id": identifier, **value}

    def catalog(self):
        import json
        with self.repo.lock:
            return {
                "drafts": [{"id": r[0], **json.loads(r[1])} for r in self.repo.db.execute("SELECT id,value FROM definition_drafts ORDER BY rowid DESC")],
                "versions": [{"id": r[0], **json.loads(r[1])} for r in self.repo.db.execute("SELECT id,value FROM definition_versions ORDER BY rowid DESC")],
                "templates": self.repo.catalog.public()["metrics"],
            }

    def _metric(self, draft, catalog, version):
        template = catalog.metrics.get(draft["template_id"])
        if template is None or template["family"] not in {"origination", "stock", "point", "cumulative"}:
            raise ValueError("Выберите зарегистрированный шаблон выдач или просрочки")
        if draft["threshold"] is not None and "threshold" not in template:
            raise ValueError("У выбранного шаблона нет DPD-порога")
        if draft["horizon"] is not None and template["family"] not in {"point", "cumulative"}:
            raise ValueError("MOB допустим только для винтажного риска")
        spec = deepcopy(template)
        for key in ("threshold", "horizon"):
            if draft[key] is not None:
                spec[key] = draft[key]
        spec.update(title=draft["title"], selection_label=draft["title"], version=str(version), aliases=[],
                    definition_template=draft["template_id"], template_version=template["version"])
        for key in ("description", "selection_qualifiers", "selection_requires_qualifier"):
            spec.pop(key, None)
        return spec

    def create(self, payload):
        parsed = cast(DraftTypes, TypeAdapter(DefinitionDraft).validate_python(payload))
        draft = parsed.model_dump()
        with self.repo.lock:
            versions = self.catalog()["versions"]
            version = 1 + max((v["version"] for v in versions if v["name"] == draft["name"] and v["kind"] == draft["kind"]), default=0)
            metric_id = draft["name"] + "__v" + str(version)
            if draft["kind"] == "metric" and metric_id in self.repo.catalog.metrics:
                raise ValueError("Идентификатор метрики уже зарегистрирован")
            spec = self._metric(draft, self.repo.catalog, version) if draft["kind"] == "metric" else None
            value = draft | {"version": version, "metric_id": metric_id if spec else None, "spec": spec,
                             "base_catalog": digest(self.repo.catalog.data)}
            if isinstance(parsed, AnalyticDraft):
                value["plan_fields"] = sorted(parsed.call.plan.model_fields_set)
            result = self._put("definition_drafts", value)
            self.repo.db.commit()
            return result

    def preview(self, identifier, payload):
        payload = PreviewInput.model_validate(payload)
        with self.repo.lock:
            draft = self._get("definition_drafts", identifier)
            if draft["base_catalog"] != digest(self.repo.catalog.data):
                raise ValueError("Каталог изменился; создайте новый черновик")
            call = None
            if draft["kind"] == "analytic":
                call = self.app.analysis_tools.bind(
                    draft["call"], plan=self._plan(draft, payload.plan),
                    snapshot_id=payload.snapshot_id,
                )
                sid = call.snapshot_id
            else:
                sid = payload.snapshot_id or payload.plan.snapshot_id or self.app.archive.latest()
                if payload.snapshot_id and payload.plan.snapshot_id and payload.snapshot_id != payload.plan.snapshot_id:
                    raise ValueError("Противоречивые snapshot_id")
            frozen = deepcopy(self.app.archive.snapshot(sid))
            if digest(frozen["catalog"]) != draft["base_catalog"]:
                raise ValueError("Снимок использует другой каталог; выберите текущий снимок")
            if draft["kind"] == "metric":
                frozen["catalog"]["metrics"][draft["metric_id"]] = draft["spec"]
                plan = payload.plan.model_copy(update={"metrics": [draft["metric_id"]], "rank_metric": None, "snapshot_id": sid})
            else:
                plan = self._plan(draft, payload.plan).model_copy(update={"snapshot_id": sid})
            engine = Engine(FrozenRepository(frozen))  # type: ignore[arg-type]
            if call is not None:
                _, plan, data = self.app.analysis_tools.execute(call, engine)
            else:
                data = engine.run(plan)
            value = {"draft_id": identifier, "snapshot_id": sid, "plan": plan.model_dump(),
                     "data": data, "base_catalog": draft["base_catalog"], "status": "PREVIEW"}
            result = self._put("definition_previews", value)
            self.repo.db.commit()
            return result

    def publish(self, identifier, payload):
        payload = PublishInput.model_validate(payload)
        with self.repo.lock, self.repo.db:
            # Serialize the identity check and publication across SQLite connections.
            self.repo.db.execute("BEGIN IMMEDIATE")
            draft = self._get("definition_drafts", identifier)
            versions = self.catalog()["versions"]
            for version in versions:
                if version["draft_id"] == identifier:
                    return version
            if any(v["kind"] == draft["kind"] and v["name"] == draft["name"]
                   and v["version"] == draft["version"] for v in versions):
                raise ValueError("Версия уже опубликована; создайте новый черновик")
            preview = self._get("definition_previews", payload.preview_id)
            if preview["draft_id"] != identifier:
                raise ValueError("Предпросмотр относится к другому черновику")
            if draft["base_catalog"] != digest(self.repo.catalog.data) or preview["snapshot_id"] != self.app.archive.latest():
                raise ValueError("Данные или каталог изменились; повторите подготовку определения")
            if draft["kind"] != "metric":
                result = self._put("definition_versions", draft | {"draft_id": identifier, "preview_id": payload.preview_id, "snapshot_id": preview["snapshot_id"]})
                self.repo.db.commit()
                return result
            previous = self.repo.catalog
            data = deepcopy(previous.data)
            data["metrics"][draft["metric_id"]] = draft["spec"]
            data["version"] = "definitions." + digest(data)[:16]
            catalog = Catalog(data=data)
            try:
                self.repo.catalog = catalog
                self.repo.db.execute("INSERT OR REPLACE INTO workspace_catalog VALUES(1,?)", (canonical(data),))
                metadata = {k: v for k, v in self.repo.metadata().items() if k != "snapshot_id"}
                metadata["revision"] += 1
                self.repo.db.execute("INSERT OR REPLACE INTO meta VALUES('revision',?)", (canonical(metadata["revision"]),))
                sid = self.app.archive.capture(metadata)
                # A registry publication is not a new portfolio observation.
                self.repo.db.execute("UPDATE snapshot_events SET processed=1 WHERE id=?", (sid,))
                value = draft | {"draft_id": identifier, "preview_id": payload.preview_id, "snapshot_id": sid}
                result = self._put("definition_versions", value)
                self.repo.db.commit()
            except Exception:
                self.repo.db.rollback()
                self.repo.catalog = previous
                raise
            self.app.engine.c = catalog
            return result


    def apply(self, identifier, payload):
        payload = ApplyInput.model_validate(payload)
        with self.repo.lock:
            version = self._get("definition_versions", identifier)
            session = self.app.session(payload.session_id)
            if payload.revision is not None and session["revision"] != payload.revision:
                raise ValueError("Анализ уже изменился; обновите страницу")
            plan = payload.plan
            if version["kind"] == "metric":
                plan = plan.model_copy(update={"metrics": [version["metric_id"]], "rank_metric": None,
                                              "snapshot_id": plan.snapshot_id or version["snapshot_id"]})
            elif version["kind"] == "analytic":
                call = self.app.analysis_tools.bind(
                    version["call"], plan=self._plan(version, plan),
                )
                return self.app.analysis_tools.run(call)
            else:
                plan = self._plan(version, plan)
            return self.app.analyze(payload.session_id, plan, expected_revision=payload.revision)


    @staticmethod
    def _plan(definition, plan):
        if definition["kind"] == "partition":
            return plan.model_copy(update={"groups": [Group.model_validate(definition["group"])]})
        if definition["kind"] == "segment":
            return Plan.model_validate(plan.model_dump() | {"filters": [
                *[f.model_dump() for f in plan.filters], *definition["predicate"],
            ]})
        if definition["kind"] == "analytic":
            template = Plan.model_validate(definition["call"]["plan"])
            saved = template.model_dump()
            # Older definitions lack explicit-field metadata; preserve their nondefaults.
            fields = definition.get("plan_fields")
            if fields is None:
                defaults = Plan().model_dump()
                fields = [key for key, value in saved.items() if value != defaults[key]]
            overrides = {key: saved[key] for key in fields if key not in {"filters", "snapshot_id"}}
            overrides.update(view=template.view, metrics=template.metrics, rank_metric=None)
            if "rank_metric" in fields:
                overrides["rank_metric"] = template.rank_metric
            return Plan.model_validate(plan.model_dump() | overrides | {
                "filters": [f.model_dump() for f in [*plan.filters, *template.filters]],
            })
        return plan
