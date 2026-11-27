"""Analyst journeys through the public chat and manual analysis endpoints."""

import os
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from conftest import ScriptedProvider
from portfolio.__main__ import load_env
from portfolio.config import Catalog
from portfolio.data import Repository
from portfolio.provider import GigaProvider
from portfolio.service import Application
from portfolio.web import create_app
from test_forecast_and_research import portfolio

METRIC = "npl30_4mob_account_rate"
QUESTION = (
    "Покажи в винтаже только NPL30+@4, доля по количеству, "
    "по вызревшим выдачам с января по апрель 2026."
)
NARROW = "Оставь только партнёрский канал (channel=partner). Остальные настройки сохрани."
REGIONS = "Добавь разбиение по регионам (region). Метрику, период и отбор сохрани."

SET_SCOPE = [
    {"type": "view", "view": "vintage"},
    {"type": "metrics", "mode": "replace", "ids": [METRIC]},
    {"type": "window", "period_from": "2026-01-01", "period_to": "2026-04-30"},
    {"type": "options", "mature_only": True},
]
PARTNER_FILTER = {"field": "channel", "op": "eq", "value": "partner"}
SET_FILTER = {"type": "filter", "mode": "set", "field": "channel", "conditions": [PARTNER_FILTER]}
ADD_REGIONS = {"type": "group", "mode": "add", "groups": [{"field": "region"}]}


@contextmanager
def workspace(path, provider, *, coverage=None):
    app = Application(Repository(path, Catalog()), provider)
    if isinstance(provider, GigaProvider):
        provider.trace = app.trace
    try:
        if coverage:
            app.upload(portfolio(coverage), replace=True)
        with TestClient(create_app(app)) as client:
            yield client
    finally:
        app.checkpoint_conn.close()
        app.repo.db.close()


def payload(response):
    assert response.status_code == 200, response.text
    return response.json()


def ask(client, session, message):
    return payload(client.post("/api/chat", json={
        "session_id": session["id"], "revision": session.get("session_revision", session.get("revision")),
        "message": message,
    }))


def scripted_analysis(provider, actions):
    provider.queue.append({"kind": "analysis", "actions": actions})


def assert_opening(result):
    assert result["kind"] == "analysis", result
    plan = result["plan"]
    assert plan["view"] == "vintage"
    assert plan["metrics"] == [METRIC]
    assert (plan["period_from"], plan["period_to"]) == ("2026-01-01", "2026-04-30")
    assert plan["mature_only"]
    assert plan["filters"] == [] and plan["groups"] == []
    assert [row[METRIC] for row in result["analysis"]["rows"]] == pytest.approx([.25] * 4)


def assert_narrowing(before, after):
    assert after["kind"] == "analysis", after
    plan = after["plan"].copy()
    filters = plan.pop("filters")
    assert filters in ([PARTNER_FILTER], [PARTNER_FILTER | {"op": "in", "value": ["partner"]}])
    assert plan == {key: value for key, value in before["plan"].items() if key != "filters"}
    assert after["analysis"]["snapshot_id"] == before["analysis"]["snapshot_id"]
    assert [row[METRIC] for row in after["analysis"]["rows"]] == pytest.approx([.8] * 4)


def assert_manual_parity(client, result):
    manual = payload(client.post("/api/sessions"))
    response = payload(client.post("/api/analyze", json={
        "session_id": manual["id"], "revision": manual["revision"],
        "plan": result["plan"] | {"snapshot_id": result["analysis"]["snapshot_id"]},
    }))
    assert response["analysis"]["rows"] == result["analysis"]["rows"]
    assert response["analysis"]["snapshot_id"] == result["analysis"]["snapshot_id"]


def assert_regrouped(before, after):
    assert after["kind"] == "analysis", after
    assert after["analysis"]["snapshot_id"] == before["analysis"]["snapshot_id"]
    plan = after["plan"].copy()
    assert [group["field"] for group in plan.pop("groups")] == ["region"]
    assert plan == {key: value for key, value in before["plan"].items() if key != "groups"}


def ask_again(client, session_id, result, message):
    return ask(client, result | {"id": session_id}, message)


def test_metric_filter_sample_and_rejection_preserve_chat_and_manual_parity(tmp_path):
    provider = ScriptedProvider()
    with workspace(tmp_path / "dialogue.sqlite", provider, coverage="2026-08-31") as client:
        session = payload(client.post("/api/sessions"))
        scripted_analysis(provider, SET_SCOPE)
        opened = ask(client, session, QUESTION)
        assert_opening(opened)
        scripted_analysis(provider, [SET_FILTER])
        narrowed = ask_again(client, session["id"], opened, NARROW)
        assert_narrowing(opened, narrowed)
        assert_manual_parity(client, narrowed)

        provider.queue.append({"kind": "sample", "limit": 7, "columns": ["loan_id", "channel"]})
        sample = ask_again(client, session["id"], narrowed, "Покажи семь договоров из этого отбора.")
        assert sample["kind"] == "sample", sample
        assert sample["data"]["returned_count"] == 7
        assert {row["channel"] for row in sample["data"]["rows"]} == {"partner"}
        after_sample = payload(client.get("/api/sessions/" + session["id"]))
        assert after_sample["plan"] == narrowed["plan"]
        assert after_sample["analysis"] == narrowed["analysis"]

        rejected_edit = [{"type": "metrics", "mode": "replace", "ids": ["unknown_metric"]}]
        scripted_analysis(provider, rejected_edit)
        scripted_analysis(provider, rejected_edit)
        rejected = ask_again(client, session["id"], sample, "Покажи незарегистрированную метрику.")
        assert rejected["kind"] == "error", rejected
        assert "Неизвестная метрика" in rejected["message"]
        saved = payload(client.get("/api/sessions/" + session["id"]))
        assert saved["plan"] == narrowed["plan"]
        assert saved["analysis"] == narrowed["analysis"]
        scripted_analysis(provider, [ADD_REGIONS])
        continued = ask(client, saved, REGIONS)
        assert_regrouped(saved, continued)


def test_session_restores_exact_analysis_and_keeps_dialogues_separate(tmp_path):
    database = tmp_path / "dialogue.sqlite"
    provider = ScriptedProvider()
    with workspace(database, provider, coverage="2026-08-31") as client:
        session = payload(client.post("/api/sessions"))
        scripted_analysis(provider, SET_SCOPE)
        opened = ask(client, session, QUESTION)
        assert_opening(opened)
        scripted_analysis(provider, [SET_FILTER])
        before = ask_again(client, session["id"], opened, NARROW)
        assert_narrowing(opened, before)
        path = "/api/sessions/" + session["id"]
        saved = payload(client.get(path))
        assert [turn["content"] for turn in saved["history"] if turn["role"] == "user"] == [QUESTION, NARROW]

    provider = ScriptedProvider()
    with workspace(database, provider, coverage="2026-09-30") as client:
        restored = payload(client.get(path))
        for key in ("revision", "plan", "history", "analysis"):
            assert restored[key] == saved[key]
        separate = payload(client.post("/api/sessions"))
        assert separate["history"] == [] and separate["plan"]["filters"] == []
        assert separate["snapshot_id"] != saved["snapshot_id"]

        scripted_analysis(provider, [ADD_REGIONS])
        continued = ask(client, restored, REGIONS)
        assert_regrouped(saved, continued)
        assert_manual_parity(client, continued)
        assert payload(client.get(path))["history"][-2] == {"role": "user", "content": REGIONS}

        artifact = continued["analysis"]["analysis_id"]
        assert payload(client.delete(path))["status"] == "cleared"
        assert client.get(path).status_code == 400
        assert client.get(path + "/inspect").status_code == 400
        assert payload(client.get("/api/sessions/" + separate["id"])) == separate
        assert payload(client.get("/api/artifacts/" + artifact)) == continued["analysis"]


@pytest.mark.skipif(os.getenv("PORTFOLIO_AGENT_OPENROUTER") != "1", reason="Live OpenRouter is opt-in")
def test_openrouter_metric_followup_and_restart(tmp_path, monkeypatch):
    previous = set(os.environ)
    load_env()
    for key in set(os.environ) - previous:
        value = os.environ.pop(key)
        monkeypatch.setenv(key, value)

    def live_provider():
        provider = GigaProvider(lambda event: None, mode="openrouter")
        assert provider.available, "Настройте ключ и модель OpenRouter"
        return provider

    def live_ask(client, session_id, before, message):
        result = ask_again(client, session_id, before, message)
        assert result["kind"] != "error", result.get("message")
        usage = result["usage"]
        assert usage["model_calls"] > 0, "Каждая реплика должна обращаться к модели"
        timing = usage["timing"]
        assert timing["total_seconds"] >= timing["analysis_seconds"]
        step = {QUESTION: "Метрика", NARROW: "Фильтр", REGIONS: "Разрез после перезапуска"}[message]
        print(f"{step}: вызовов {usage['model_calls']} | всего {timing['total_seconds']} с | "
              f"модель {timing['model_seconds']} с | расчёт {timing['analysis_seconds']} с")
        return result

    database = tmp_path / "openrouter.sqlite"
    provider = live_provider()
    try:
        with workspace(database, provider, coverage="2026-08-31") as client:
            session = payload(client.post("/api/sessions"))
            opened = live_ask(client, session["id"], session, QUESTION)
            assert_opening(opened)
            assert_manual_parity(client, opened)
            narrowed = live_ask(client, session["id"], opened, NARROW)
            assert_narrowing(opened, narrowed)
            assert_manual_parity(client, narrowed)
    finally:
        provider.close()

    provider = live_provider()
    try:
        with workspace(database, provider, coverage="2026-09-30") as client:
            restored = payload(client.get("/api/sessions/" + session["id"]))
            assert restored["analysis"] == narrowed["analysis"]
            continued = live_ask(client, session["id"], restored, REGIONS)
            assert_regrouped(restored, continued)
            assert_manual_parity(client, continued)
    finally:
        provider.close()
