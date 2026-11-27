"""Server snapshots follow the same explicit build and publication as uploaded files."""

from conftest import ScriptedProvider
from fastapi.testclient import TestClient

from portfolio.config import Catalog
from portfolio.data import Repository
from portfolio.service import Application
from portfolio.synthetic import DATES, source_snapshots
from portfolio.web import create_app


def test_server_snapshots_stage_build_and_publish_in_order(tmp_path):
    root = tmp_path / "snapshots"
    june, july, august, september = DATES
    snapshots = source_snapshots()
    for at in (june, july, august):
        folder = root / at
        folder.mkdir(parents=True)
        for name, content in snapshots[at].items():
            if at != august or name != "overdue.csv":
                (folder / name).write_bytes(content)
    (root / september).symlink_to(root / june, target_is_directory=True)

    service = Application(Repository(tmp_path / "portfolio.sqlite", Catalog()), ScriptedProvider())
    with TestClient(create_app(service, demo_root=root)) as client:
        page = client.get("/prepare")
        assert page.status_code == 200
        assert 'id="serverDemo"' in page.text
        assert client.get("/api/preparation").json()["demo_dates"] == [june, july]
        for not_available in (august, september, "2026-01-31"):
            assert client.post(f"/api/preparation/demo/{not_available}").status_code == 404

        previous = None
        for month in (june, july):
            response = client.post(f"/api/preparation/demo/{month}")
            assert response.status_code == 200, response.text
            batch = response.json()
            assert set(batch["sources"]) == {"applications", "monthly", "overdue"}
            assert not batch["builds"]
            assert client.get("/api/status").json()["data"].get("coverage") == previous
            response = client.post(f"/api/preparation/batches/{batch['id']}/build")
            assert response.status_code == 200, response.text
            build = response.json()
            assert build["report"]["coverage"] == month
            assert client.get("/api/status").json()["data"].get("coverage") == previous
            response = client.post(f"/api/preparation/builds/{build['id']}/publish")
            assert response.status_code == 200, response.text
            assert response.json()["coverage"] == month
            previous = month

        (root / august / "overdue.csv").write_bytes(bytes([255]))
        before = client.get("/api/preparation").json()["batches"]
        response = client.post(f"/api/preparation/demo/{august}")
        assert response.status_code == 400, response.text
        assert client.get("/api/preparation").json()["batches"] == before
        assert client.get("/api/status").json()["data"]["coverage"] == july

    with TestClient(create_app(service)) as client:
        assert client.get("/api/preparation").json()["demo_dates"] == []
        assert client.post(f"/api/preparation/demo/{june}").status_code == 404
