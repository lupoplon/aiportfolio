"""Chronological uploads exercise real source records and the existing service."""

import copy
import io
import zipfile

import pytest
from conftest import ScriptedProvider
from fastapi.testclient import TestClient

from portfolio.config import Catalog
from portfolio.contracts import Condition, Plan
from portfolio.data import Repository
from portfolio.service import Application
from portfolio.web import create_app


def test_empty_dashboard_does_not_index_or_make_traces(tmp_path):
    class CountingProvider(ScriptedProvider):
        calls = 0

        def embed(self, texts):
            self.calls += 1
            return super().embed(texts)

    provider = CountingProvider()
    app = Application(Repository(tmp_path / "empty.sqlite", Catalog()), provider)
    try:
        with TestClient(create_app(app)) as client:
            sid = client.post("/api/sessions").json()["id"]
            assert client.get("/api/status").json()["data"] == {}
            assert client.get("/api/sessions/" + sid + "/inspect").json()["traces"] == []
            assert provider.calls == 0
            assert app.repo.db.execute("SELECT count(*) FROM traces").fetchone()[0] == 0
            from portfolio.demo import bundles

            app.upload(bundles(count=32)["2026-06-01"])
            provider.queue.append(
                {"kind": "knowledge", "query": "Какие ключи связывают заявки, выдачи и срезы?"}
            )
            result = client.post(
                "/api/chat", json={"session_id": sid, "message": "Объясни связи таблиц"}
            ).json()
            assert result["kind"] == "knowledge"
            assert provider.calls > 0
    finally:
        app.checkpoint_conn.close()
        app.repo.db.close()


def test_newly_saved_monitor_waits_for_new_dataset(app):
    sid = app.new_session()["id"]
    app.analyze(sid, Plan(view="calendar", metrics=["dpd30_balance_rate"]))
    result = app.turn(
        sid, "save", proposal={"kind": "monitor", "action": "save", "name": "calendar"}
    )
    assert result["kind"] == "monitor"
    comparison = app.monitors()[0]["comparison"]
    assert comparison["status"] == "WAITING_FOR_NEW_DATA"
    assert comparison["rows"] == []


def test_chronological_archives_monitor_changes_and_replay(tmp_path, monkeypatch):
    from portfolio.synthetic import chronological_bundles

    monkeypatch.setenv("EDA_MVP_ENABLED", "1")
    bundles = chronological_bundles(per_group=200)
    assert list(bundles) == ["2026-06-30", "2026-07-31", "2026-08-31", "2026-09-30"]
    assert bundles == chronological_bundles(per_group=200)
    app = Application(Repository(tmp_path / "sequence.sqlite", Catalog()), ScriptedProvider())
    previous = {r: {} for r in app.repo.catalog.tables}
    old_artifacts = []
    try:
        with TestClient(create_app(app)) as client:
            for i, (date, content) in enumerate(bundles.items()):
                with zipfile.ZipFile(io.BytesIO(content)) as archive:
                    assert set(archive.namelist()) == {
                        "applications.csv",
                        "loans.csv",
                        "monthly.csv",
                    }
                bundle = app.repo.read_bundle(content)
                for role, records in bundle.items():
                    keys = [
                        app.repo.catalog.col(k, role) for k in app.repo.catalog.tables[role]["key"]
                    ]
                    current = {tuple(r[k] for k in keys): r for r in records}
                    assert all(current[k] == r for k, r in previous[role].items())
                    previous[role] = current
                metadata = app.upload(content)
                assert metadata["coverage"] == date
                if i == 0:
                    sid = client.post("/api/sessions").json()["id"]
                    plan = Plan(
                        view="calendar",
                        metrics=["dpd30_balance_rate"],
                        filters=[
                            Condition(field="partner_id", op="eq", value="P1"),
                            Condition(field="score", op="lt", value=550),
                            Condition(field="origination_date", op="lte", value="2026-02-28"),
                        ],
                    )
                    app.analyze(sid, plan)
                    app.turn(
                        sid,
                        "save",
                        proposal={"kind": "monitor", "action": "save", "name": "monthly"},
                    )
                    draft_plan = Plan(metrics=["npl30_4mob"], period_from="2026-02-01")
                    app.analyze(sid, draft_plan)
                    draft = app.turn(
                        sid,
                        "draft",
                        proposal={
                            "kind": "monitor_rule",
                            "action": "draft",
                            "name": "NPL",
                            "predicate": [
                                {"field": "partner_id", "op": "eq", "value": "P1"},
                                {"field": "score", "op": "lt", "value": 550},
                            ],
                        },
                    )["data"]
                    app.turn(
                        sid,
                        "activate",
                        proposal={
                            "kind": "monitor_rule",
                            "action": "activate",
                            "monitor_id": draft["monitor_id"],
                        },
                    )
                    baseline = copy.deepcopy(app.monitors()[0]["value"]["baseline"])
                    assert app.monitors()[0]["comparison"]["rows"] == []
                else:
                    comparison = client.get("/api/monitors").json()[0]["comparison"]
                    assert comparison["status"] == "NEW_PERIOD"
                    assert (
                        comparison["rows"][0]["before_period"]
                        != comparison["rows"][0]["after_period"]
                    )
                    assert comparison["rows"][0]["before"] == pytest.approx(0.06)
                    assert comparison["rows"][0]["after"] == pytest.approx(
                        [0.06, 0.12, 0.16, 0.04][i]
                    )
                    assert app.monitors()[0]["value"]["baseline"] == baseline
                    view = client.get("/api/pinned-monitors").json()[0]
                    assert view["evaluation"]["as_of"] == date
                    assert (
                        view["previous_evaluation"]["snapshot_id"]
                        != view["evaluation"]["snapshot_id"]
                    )
                evaluations = app.monitoring.evaluations()
                assert evaluations[-1]["value"] == pytest.approx(
                    [0.048, 0.072, 0.09066666666666667, 0.076][i]
                )
                old_artifacts.append(
                    copy.deepcopy(app.archive.artifact(evaluations[-1]["analysis_id"]))
                )
                repeat = app.upload(content)
                assert repeat["snapshot_id"] == metadata["snapshot_id"]
                assert len(app.monitoring.evaluations()) == i + 1
            assert [a["type"] for a in app.monitoring.alerts()] == ["breached", "recovered"]
            assert [a["evaluation"]["as_of"] for a in app.monitoring.alerts()] == [
                "2026-08-31",
                "2026-09-30",
            ]
            for artifact in old_artifacts:
                assert app.archive.artifact(artifact["analysis_id"]) == artifact
            assert not app.provider.payloads
    finally:
        app.checkpoint_conn.close()
        app.repo.db.close()


def test_same_period_unchanged_is_suppressed_and_correction_is_labeled(app):
    import csv

    from portfolio.demo import bundles

    sid = app.new_session()["id"]
    app.analyze(sid, Plan(view="calendar", metrics=["dpd30_balance_rate"]))
    app.turn(sid, "save", proposal={"kind": "monitor", "action": "save", "name": "correction"})
    original = bundles(count=96)["2026-06-01"]

    def patch(content, filename, change):
        output = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(content)) as source, zipfile.ZipFile(output, "w") as target:
            for name in source.namelist():
                raw = source.read(name)
                if name == filename:
                    reader = csv.DictReader(io.StringIO(raw.decode()))
                    fields = reader.fieldnames
                    records = list(reader)
                    change(records)
                    text = io.StringIO()
                    writer = csv.DictWriter(text, fieldnames=fields)
                    writer.writeheader()
                    writer.writerows(records)
                    raw = text.getvalue().encode()
                target.writestr(name, raw)
        return output.getvalue()

    changed = patch(
        original, "applications.csv", lambda rows: rows[0].update(region="unrelated-edit")
    )
    app.upload(changed)
    comparison = app.monitors()[0]["comparison"]
    assert comparison["status"] == "NO_NEW_OBSERVATIONS" and comparison["rows"] == []

    def correct(rows):
        row = next(
            r for r in rows if r["snapshot_date"] == "2026-06-30" and r["status"] == "active"
        )
        row["days_past_due"] = "90" if int(row["days_past_due"]) < 30 else "0"

    app.upload(patch(changed, "monthly.csv", correct))
    comparison = app.monitors()[0]["comparison"]
    assert comparison["status"] == "CORRECTION"
    assert comparison["before_as_of"] == comparison["after_as_of"] == "2026-06-30"
    assert comparison["rows"] and all(r["before"] != r["after"] for r in comparison["rows"])


def test_folder_distribution_and_help_downloads(tmp_path):
    from portfolio.synthetic import DATES, write_demo

    folder = tmp_path / "data/local/snapshots"
    write_demo(folder)
    assert not list(folder.rglob("*.zip"))
    app = Application(
        Repository(tmp_path / "help.sqlite", Catalog()), ScriptedProvider(), root=tmp_path
    )
    try:
        with TestClient(create_app(app)) as client:
            assert client.get("/help/upload").status_code == 200
            assert "DECISION" in client.get("/help/upload").text
            for at in DATES:
                for name in (
                    "applications.csv",
                    "loans.csv",
                    "monthly.csv",
                    "features.csv",
                    "bki.csv",
                ):
                    response = client.get(f"/api/demo-data/{at}/{name}")
                    assert response.status_code == 200
                    assert response.content == (folder / at / name).read_bytes()
            assert client.get("/api/demo-data/.env").status_code == 404
            assert client.get("/api/demo-data/2026-06-30/.env").status_code == 404
            assert client.get("/api/demo-data/2020-01-01/loans.csv").status_code == 404
            assert client.get("/api/status").json()["data"] == {}
    finally:
        app.checkpoint_conn.close()
        app.repo.db.close()


def test_lazy_index_reuses_vectors_until_document_or_model_changes(tmp_path):
    from portfolio.knowledge import Knowledge

    class CountingProvider(ScriptedProvider):
        def __init__(self):
            super().__init__()
            self.batches = []

        def embed(self, texts):
            self.batches.append(list(texts))
            return super().embed(texts)

    source = tmp_path / "docs/data-model/credit-portfolio.md"
    source.parent.mkdir(parents=True)
    source.write_text("# Методика\n\n## Связи\nloan_id связывает выдачу и наблюдения.")
    provider = CountingProvider()
    repo = Repository(tmp_path / "knowledge.sqlite", Catalog())
    try:
        knowledge = Knowledge(repo, provider, tmp_path)
        assert not provider.batches
        knowledge.ensure_ready()
        assert len(provider.batches) == 1
        knowledge.ensure_ready()
        assert len(provider.batches) == 1
        provider.embedding_model = "another-version"
        knowledge.ensure_ready()
        assert len(provider.batches) == 2
        source.write_text(source.read_text() + "\napplication_id связывает заявку и выдачу.")
        knowledge.ensure_ready()
        assert len(provider.batches) == 3
        knowledge.ensure_ready()
        assert len(provider.batches) == 3
    finally:
        repo.db.close()
