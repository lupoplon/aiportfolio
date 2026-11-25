"""Small source-fact fixtures and a scripted model: never a phrase parser."""

from collections import deque
from pathlib import Path

import pytest

from portfolio.__main__ import load_env
from portfolio.config import Catalog
from portfolio.data import Repository
from portfolio.demo import bundles
from portfolio.provider import ProviderError
from portfolio.service import Application


class ScriptedProvider:
    available = True
    model = "scripted-test"

    def __init__(self):
        self.queue = deque()
        self.payloads = []

    def propose(self, payload):
        from portfolio.contracts import validate_request

        self.payloads.append(payload)
        if not self.queue:
            raise ProviderError("Нет следующего тестового предложения")
        return validate_request(self.queue.popleft())

    def summarize(self, history):
        return "Рабочий анализ сохранён в точных параметрах."

    def explain(self, query, documents):
        return documents[0]["title"] + " · " + documents[0]["revision"]

    def embed(self, texts):
        # Controlled vectors verify fusion, not real-language semantic quality.
        return [[1.0, float("DPD" in text), float("заяв" in text.lower())] for text in texts]


@pytest.fixture
def app(tmp_path):
    c = Catalog()
    repo = Repository(tmp_path / "portfolio.sqlite", c)
    provider = ScriptedProvider()
    service = Application(repo, provider, root=Path(__file__).resolve().parents[1])
    service.upload(bundles(c, count=96)["2026-06-01"])
    service.knowledge.refresh()
    yield service
    repo.db.close()


def turn(app, sid, message, request):
    app.provider.queue.append(request)
    result = app.turn(sid, message)
    assert result["kind"] != "error", result
    return result


def analysis(actions):
    return {"kind": "analysis", "actions": actions}


@pytest.fixture
def workspace(tmp_path, request):
    """One real core, separate database, explicit source-fact size per scenario."""
    load_env()
    config = getattr(request, "param", {})
    service = Application(Repository(tmp_path / "scenario.sqlite", Catalog()))
    try:
        service.upload(bundles(service.repo.catalog, count=config.get("count", 360))["2026-06-01"])
        service.knowledge.refresh()
        yield service
    finally:
        service.checkpoint_conn.close()
        service.repo.db.close()
