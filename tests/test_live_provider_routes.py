"""Opt-in real LLM journeys on both configured transports, no scripted planner.

Run PORTFOLIO_PROVIDER_LIVE=1 python -m pytest tests/test_live_provider_routes.py -v.
Only seeded application/loan/performance records and repository methodology are
sent. Databases and traces are isolated in pytest temp directories, never runtime/.
"""

import copy
import os
from pathlib import Path

import pytest

from eda_agent.fixtures import credit_bundle
from portfolio.__main__ import load_env
from portfolio.config import Catalog
from portfolio.contracts import Plan
from portfolio.data import Repository
from portfolio.provider import GigaProvider
from portfolio.service import Application

pytestmark = pytest.mark.skipif(
    os.getenv("PORTFOLIO_PROVIDER_LIVE") != "1", reason="Real provider tests are opt-in"
)


@pytest.fixture(scope="module", params=["gigachat", "openrouter"])
def live_app(request, tmp_path_factory):
    # Restore only keys added by .env, even when provider setup fails.
    previous = set(os.environ)
    provider = app = None
    try:
        load_env()
        os.environ.setdefault("EDA_MVP_ENABLED", "1")
        mode = request.param
        provider = GigaProvider(lambda e: None, mode=mode)
        assert provider.available, f"{mode}: configure credentials before running live tests"
        directory = tmp_path_factory.mktemp("real-" + mode)
        app = Application(
            Repository(directory / "portfolio.sqlite", Catalog()),
            provider,
            root=Path(__file__).resolve().parents[1],
        )
        provider.trace = app.trace
        app.upload(credit_bundle("S1"))
        app.knowledge.refresh()
        yield app
    finally:
        if provider:
            provider.close()
        if app:
            app.checkpoint_conn.close()
            app.repo.db.close()
        for key in set(os.environ) - previous:
            os.environ.pop(key, None)


def ask(app, sid, message):
    result = app.turn(sid, message)
    assert result["kind"] != "error", f"{app.provider.mode}: {result.get('message')}"
    assert result["usage"]["model_calls"] > 0, "Live test must invoke the real model"
    return result


def test_metric_followups_and_static_parity(live_app):
    app = live_app
    sid = app.new_session()["id"]
    result = ask(
        app, sid, "Покажи только NPL30+ на MOB4 по зрелым винтажам за 2026 год, без группировок."
    )
    assert result["kind"] == "analysis"
    plan = result["plan"]
    assert plan["metrics"] == ["npl30_4mob"] and plan["mature_only"]
    assert plan["horizon"] == 4
    assert plan["period_from"] == "2026-01-01" and plan["period_to"].startswith("2026-")
    expected = app.engine.run(
        Plan.model_validate(plan).model_copy(
            update={"snapshot_id": result["analysis"]["snapshot_id"]}
        )
    )
    assert result["analysis"]["rows"] == expected["rows"]
    follow = ask(app, sid, "Оставь только channel=partner. Метрику, период и зрелость не меняй.")
    from portfolio.engine import condition_matches

    channel_filters = [f for f in follow["plan"]["filters"] if f["field"] == "channel"]
    assert channel_filters and all(
        condition_matches("partner", f["op"], f["value"]) for f in channel_filters
    )
    assert not all(condition_matches("direct", f["op"], f["value"]) for f in channel_filters)
    for key in ("metrics", "period_from", "period_to", "mature_only"):
        assert follow["plan"][key] == plan[key]
    narrowed = ask(
        app,
        sid,
        "Добавь только фильтр score от 500 включительно до 550 не включительно; остальные фильтры сохрани.",
    )
    assert [f for f in narrowed["plan"]["filters"] if f["field"] == "channel"] == channel_filters
    assert {
        (f["op"], f["value"]) for f in narrowed["plan"]["filters"] if f["field"] == "score"
    } == {("gte", 500), ("lt", 550)}
    assert narrowed["plan"]["metrics"] == plan["metrics"]


def test_sample_without_replacing_analysis(live_app):
    app = live_app
    sid = app.new_session()["id"]
    before = app.session(sid)["plan"]
    result = ask(
        app,
        sid,
        "Покажи sample: 7 кредитов из текущей выборки, колонки loan_id, score, channel. Основной анализ не меняй.",
    )
    assert result["kind"] == "sample"
    assert result["data"]["returned_count"] == 7
    assert app.session(sid)["plan"] == before


def test_mvp_discovery_and_draft(live_app):
    app = live_app
    sid = app.new_session()["id"]
    result = ask(
        app,
        sid,
        "Выполни discover_segments: найди плохие сочетания channel и score по NPL30@4MOB, только зрелые, min_n=200, максимум 100 кандидатов. Фиксированные границы score: 0, 500, 550, 700, 1000.",
    )
    assert result["kind"] == "discover_segments"
    data = result["data"]
    assert data["rows"] and data["mature_only"]
    assert data["rows"][0]["segment_ref"] == "partner_score_500_550@1"
    frozen = copy.deepcopy(data)
    saved = ask(
        app,
        sid,
        "Сохрани первый найденный сегмент как live_risky_partner и предложи только черновик мониторинга. Не активируй его.",
    )
    assert saved["kind"] == "segment"
    assert saved["data"]["id"] == "live_risky_partner"
    assert saved["data"]["monitor_draft"]["status"] == "DRAFT"
    assert not any(m["active"] for m in app.monitoring.definitions())
    assert app.archive.artifact(data["analysis_id"]) == frozen


def test_four_point_deterioration(live_app):
    app = live_app
    sid = app.new_session()["id"]
    result = ask(
        app,
        sid,
        "Выполни consecutive_deterioration: найди сегменты с тремя ухудшениями NPL30@4MOB подряд по зрелым сопоставимым винтажам. Нужны четыре точки, min_n=200.",
    )
    assert result["kind"] == "consecutive_deterioration"
    flagged = [r for r in result["data"]["rows"] if r["is_consecutive_deterioration"]]
    assert flagged and all(len(r["values"]) == 4 and len(r["deltas"]) == 3 for r in flagged)


def test_early_warning_and_no_invented_forecast(live_app):
    app = live_app
    sid = app.new_session()["id"]
    result = ask(
        app,
        sid,
        "Выполни early_warning для молодых винтажей: сравни наблюдаемый FD first_payment_delay на MOB1 с историей на том же MOB1, минимум 200 кредитов. NPL30@4MOB ещё не созрел, модели прогноза нет.",
    )
    assert result["kind"] == "early_warning"
    data = result["data"]
    assert data["rows"] and data["forecast_status"] == "unavailable"
    assert all(r["current_mob"] == r["reference_mob"] == 1 for r in data["rows"])
    assert all(
        r["npl30_4mob"]["value"] is None and r["npl30_4mob"]["status"] == "IMMATURE_COHORT"
        for r in data["rows"]
    )


def test_partner_and_missing_economics(live_app):
    app = live_app
    sid = app.new_session()["id"]
    result = ask(
        app,
        sid,
        "Выполни partner_diagnostics: сравни партнёров по объёму, approval и зрелому NPL30@4MOB, min_n=200.",
    )
    assert result["kind"] == "partner_diagnostics" and result["data"]["rows"]
    assert result["data"]["rows"][0]["partner_id"] == "P1"
    economics = ask(
        app,
        sid,
        "Проверь доступность Profit и NPV: funding и cashflow forecasts не подключены. Ничего не подставляй вместо отсутствующих данных.",
    )
    assert economics["kind"] == "economic_availability"
    assert economics["data"]["status"] == "UNAVAILABLE"
    assert all(r["value"] is None and r["missing_inputs"] for r in economics["data"]["rows"])


def test_grounded_methodology(live_app):
    app = live_app
    sid = app.new_session()["id"]
    before = app.session(sid)["plan"]
    result = ask(
        app,
        sid,
        "Объясни по документации методику: по каким ключам связаны заявки, выдачи и месячные срезы? Не меняй анализ.",
    )
    assert result["kind"] == "knowledge" and result["sources"]
    assert result["plan"] == before
    assert all(s["source"] and s["revision"] for s in result["sources"])
