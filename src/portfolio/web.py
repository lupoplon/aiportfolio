"""Thin HTTP adapter: business logic stays in the application and engine."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .analysis_tools import AnalysisToolCall
from .columns import ColumnSettings
from .contracts import Plan
from .definitions import ApplyInput, DefinitionDraft, PreviewInput, PublishInput


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str
    message: str = Field(min_length=1, max_length=6000)
    revision: int | None = None


class AnalysisInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str
    plan: Plan
    revision: int | None = None


class PreparationBatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="", max_length=100)


class ActionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str
    request: dict
    description: str = Field(default="Действие интерфейса", max_length=6000)
    revision: int | None = None


def create_app(service, *, demo_root: Path | None = None):
    @asynccontextmanager
    async def lifespan(_app):
        async def retention_worker():
            while True:
                await asyncio.sleep(60)
                await asyncio.to_thread(service.retention)

        worker = asyncio.create_task(retention_worker())
        yield
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass

    app = FastAPI(title="Кредитный портфель", lifespan=lifespan)
    static = Path(__file__).parent / "static"
    app.mount("/static", StaticFiles(directory=static), name="static")

    @app.exception_handler(ValueError)
    async def invalid(_request, exc):
        from fastapi.responses import JSONResponse

        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.get("/")
    def index():
        return FileResponse(static / "index.html")

    @app.get("/help/upload")
    def upload_help():
        return FileResponse(static / "upload.html")

    @app.get("/api/demo-data/{as_of}/{filename}")
    def demo_source(as_of: str, filename: str):
        from .synthetic import DATES

        allowed = {
            "applications.csv",
            "loans.csv",
            "monthly.csv",
            "overdue.csv",
            "features.csv",
            "bki.csv",
            "README.md",
        }
        if as_of not in DATES or filename not in allowed:
            raise HTTPException(404, "Пример не найден")
        path = service.knowledge.root / "data/local/snapshots" / as_of / filename
        if not path.is_file():
            raise HTTPException(404, "Создайте примеры командой make data")
        return FileResponse(path, filename=filename)

    @app.get("/api/demo-data/{filename}")
    def demo_file(filename: str):
        from .synthetic import DATES

        allowed = {f"portfolio-{at}.zip" for at in DATES} | {
            "portfolio-updates-2026.zip",
            "SYNTHETIC_WALKTHROUGH.md",
            "UPLOAD_FORMAT.md",
        }
        folder = "data/local/snapshots" if filename.endswith(".md") else "data/local"
        path = service.knowledge.root / folder / filename
        if filename not in allowed or not path.is_file():
            raise HTTPException(404, "Пример не найден. Создайте архивы командой make data.")
        return FileResponse(path, filename=filename)

    @app.get("/prepare")
    def preparation_page():
        return FileResponse(static / "prepare.html")

    @app.get("/api/preparation")
    def preparation_status():
        from .preparation import SOURCES
        from .server_snapshots import available

        return {
            "sources": SOURCES,
            "batches": service.preparation.batches(),
            "demo_dates": available(demo_root),
        }

    @app.post("/api/preparation/demo/{as_of}")
    def preparation_demo(as_of: str):
        from .server_snapshots import snapshot_files

        files = snapshot_files(demo_root, as_of)
        if files is None:
            raise HTTPException(404, "Снимок отсутствует на сервере")
        limit = service.repo.catalog.data["limits"]["max_upload_bytes"]
        sources = {}
        for kind, path in files.items():
            try:
                with path.open("rb") as source:
                    content = source.read(limit + 1)
            except OSError as exc:
                raise HTTPException(409, "Не удалось прочитать снимок на сервере") from exc
            if len(content) > limit:
                raise HTTPException(413, "Слишком большой файл в серверном снимке")
            sources[kind] = content
        return service.preparation.stage_batch("Демо · " + ".".join(as_of.split("-")[::-1]), sources)

    @app.post("/api/preparation/batches")
    def preparation_batch(payload: PreparationBatchInput):
        return service.preparation.create(payload.name)

    @app.get("/api/preparation/batches/{bid}")
    def preparation_batch_status(bid: str):
        return service.preparation.batch(bid)

    @app.delete("/api/preparation/batches/{bid}")
    def preparation_delete(bid: str):
        return service.preparation.delete(bid)

    @app.put("/api/preparation/batches/{bid}/sources/{kind}")
    async def preparation_source(bid: str, kind: str, request: Request, format: str = "csv", sheet: str | None = None):
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > service.repo.catalog.data["limits"]["max_upload_bytes"]:
                raise HTTPException(413, "Слишком большой файл")
            chunks.append(chunk)
        return await asyncio.to_thread(service.preparation.stage, bid, kind, b"".join(chunks), format=format, sheet=sheet)

    @app.post("/api/preparation/workbook-sheets")
    async def preparation_sheets(request: Request):
        from .source_formats import sheets

        chunks, size = [], 0
        limit = service.repo.catalog.data["limits"]["max_upload_bytes"]
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise HTTPException(413, "Слишком большой файл")
            chunks.append(chunk)
        return {"sheets": await asyncio.to_thread(sheets, b"".join(chunks), limit)}

    @app.delete("/api/preparation/batches/{bid}/sources/{kind}")
    def preparation_remove(bid: str, kind: str):
        return service.preparation.remove(bid, kind)

    @app.get("/api/preparation/batches/{bid}/columns")
    def preparation_columns(bid: str):
        return service.preparation.columns(bid)

    @app.put("/api/preparation/batches/{bid}/columns")
    def preparation_configure_columns(bid: str, payload: ColumnSettings):
        return service.preparation.configure_columns(bid, payload)

    @app.post("/api/preparation/batches/{bid}/build")
    def preparation_build(bid: str):
        return service.preparation.build(bid)

    @app.get("/api/preparation/builds/{build_id}/progress")
    def preparation_progress(build_id: str):
        return {"stage": service.publication_progress.get(build_id)}

    @app.get("/api/preparation/builds/{build_id}/{filename}")
    def preparation_download(build_id: str, filename: str):
        field = {
            "mart.csv": "mart", "dpd_components.csv": "dpd_components.csv",
            "data_issues.csv": "data_issues.csv", "report.json": "report.json",
            "catalog.json": "catalog.json",
        }.get(filename)
        if field is None:
            raise HTTPException(404, "Результат не найден")
        return Response(
            service.preparation.output(build_id, field),
            media_type="application/json" if filename.endswith(".json") else "text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post("/api/preparation/builds/{build_id}/publish")
    def preparation_publish(build_id: str):
        with service.repo.lock:
            return service.publish_preparation(build_id)

    @app.get("/configure")
    def configuration_page():
        return FileResponse(static / "configure.html")

    @app.get("/api/definitions")
    def definitions():
        return service.definitions.catalog()

    @app.post("/api/definitions/drafts")
    def definition_draft(payload: DefinitionDraft):
        return service.definitions.create(payload)

    @app.post("/api/definitions/drafts/{identifier}/preview")
    def definition_preview(identifier: str, payload: PreviewInput):
        return JSONResponse(service.definitions.preview(identifier, payload))

    @app.post("/api/definitions/drafts/{identifier}/publish")
    def definition_publish(identifier: str, payload: PublishInput):
        return service.definitions.publish(identifier, payload)

    @app.post("/api/definitions/versions/{identifier}/apply")
    def definition_apply(identifier: str, payload: ApplyInput):
        return service.definitions.apply(identifier, payload)

    @app.get("/api/status")
    def status():
        with service.repo.lock:
            return {
                "data": service.repo.metadata(),
                "model_available": service.provider.available,
                "model": service.provider.model,
                "retention_days": service.retention_days,
                "ci_method": service.ci_method,
                "mvp_enabled": __import__("os").getenv("EDA_MVP_ENABLED", "0") == "1",
            }

    @app.get("/api/catalog")
    def catalog():
        return service.repo.catalog.public()

    @app.get("/api/controls")
    def controls():
        with service.repo.lock:
            return service.engine.controls()

    @app.get("/api/sessions")
    def sessions():
        with service.repo.lock:
            service.retention()
            return service.sessions()

    @app.post("/api/sessions")
    def new_session():
        return service.new_session()

    @app.get("/api/sessions/{sid}")
    def session(sid: str):
        with service.repo.lock:
            session = service.session(sid)
            result = service.current_results.get(sid)
            if result is None and session.get("analysis_id"):
                result = service.archive.artifact(session["analysis_id"])
            return session | {"analysis": result}

    @app.delete("/api/sessions/{sid}")
    def clear(sid: str):
        with service.repo.lock:
            service.clear(sid)
            return {"status": "cleared"}

    @app.get("/api/sessions/{sid}/inspect")
    def inspect_session(sid: str):
        with service.repo.lock:
            return service.inspect(sid)

    @app.post("/api/chat")
    def chat(payload: Message):
        return service.turn(payload.session_id, payload.message, expected_revision=payload.revision)

    @app.post("/api/analyze")
    def analyze(payload: AnalysisInput):
        return service.analyze(payload.session_id, payload.plan, expected_revision=payload.revision)

    @app.get("/api/analysis-tools")
    def analysis_tools():
        return service.analysis_tools.catalog()

    @app.post("/api/analysis-tools/run")
    def run_analysis_tool(payload: AnalysisToolCall):
        # Preserve _sample evidence; FastAPI otherwise strips keys beginning with _sa.
        return JSONResponse(service.analysis_tools.run(payload))

    @app.get("/api/forecasts")
    def saved_forecasts():
        with service.repo.lock:
            views = sorted(service.repo.objects("forecast_view"), key=lambda item: item["created_at"], reverse=True)
            rows = []
            for item in views[:200]:
                ref = item["value"]
                artifact = service.archive.artifact(ref["analysis_id"])
                index = ref["index"]
                rows.append(artifact["rows"][index] | {
                    "index": index, "as_of": artifact["as_of"], "analysis_id": artifact["analysis_id"],
                })
            return rows[:200]

    @app.get("/api/monitors")
    def monitors():
        with service.repo.lock:
            return service.monitors()

    @app.post("/api/monitors/recalculate")
    def recalculate():
        with service.repo.lock:
            service.recalculate()
            return service.monitors()

    @app.post("/api/actions")
    def action(payload: ActionInput):
        # Same typed boundary for explicit UI buttons and model proposals.
        return service.turn(
            payload.session_id,
            payload.description,
            proposal=payload.request,
            expected_revision=payload.revision,
        )

    @app.get("/api/artifacts/{analysis_id}")
    def artifact(analysis_id: str):
        with service.repo.lock:
            return service.archive.artifact(analysis_id)

    @app.get("/api/alerts")
    def alerts():
        with service.repo.lock:
            return {
                "alerts": service.monitoring.alerts(),
                "evaluations": service.monitoring.evaluations(),
            }

    @app.get("/api/pinned-monitors")
    def pinned_monitors():
        with service.repo.lock:
            return service.monitoring.views()

    return app
