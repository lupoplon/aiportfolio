"""Optional live scenarios through Application, without HTTP or a browser.

Run with PORTFOLIO_LIVE_TEST=1 and a configured GIGACHAT_CLOUD_KEY.
Each test uses an isolated synthetic portfolio and never writes to the user's database.
"""

import os

import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("PORTFOLIO_LIVE_TEST") != "1", reason="Live GigaChat tests are opt-in"
)


def ask(app, session, message):
    result = app.turn(session, message)
    assert result["kind"] != "error", result.get("message")
    return result


def test_initial_dashboard_and_first_region_question(workspace):
    app = workspace
    initial = app.new_session()
    assert initial["analysis"]["rows"]
    before = initial["plan"]
    result = ask(app, initial["id"], "Разбей по регионам")
    assert result["kind"] == "analysis"
    assert result["plan"]["view"] == before["view"]
    assert result["plan"]["metrics"] == before["metrics"]
    assert [group["field"] for group in result["plan"]["groups"]] == ["region"]
    assert result["analysis"]["rows"]
    assert any(event["kind"] == "llm" for event in app.inspect(initial["id"])["traces"])


def test_intersection_of_score_and_origination_cohorts(workspace):
    app = workspace
    sid = app.new_session()["id"]
    first = ask(app, sid, "Покажи динамику портфеля по отчётным месяцам с долей DPD30+ по сумме")
    assert first["plan"]["view"] == "calendar"
    score = ask(app, sid, "Разбей скорбалл с шагом 100")
    assert any(
        group["field"] == "score" and group["width"] == 100 for group in score["plan"]["groups"]
    )
    final = ask(app, sid, "Добавь разрез выдач: до 1 января 2025 и начиная с 1 января 2025")
    assert final["plan"]["view"] == "calendar"
    assert {group["field"] for group in final["plan"]["groups"]} == {"score", "origination_date"}
    assert all("score" in row and "origination_date" in row for row in final["analysis"]["rows"])


def test_count_and_methodology_do_not_change_analysis(workspace):
    app = workspace
    initial = app.new_session()
    sid = initial["id"]
    result = ask(app, sid, "Сколько уникальных клиентов в текущем сегменте?")
    assert result["kind"] == "sql"
    assert result["plan"] == initial["plan"]
    assert list(result["data"]["rows"][0].values()) == [
        len({row["customer_id"] for row in app.engine.loans})
    ]
    knowledge = ask(app, sid, "По каким ключам связаны заявки, выдачи и месячные срезы?")
    assert knowledge["kind"] == "knowledge"
    assert knowledge["sources"]
    assert knowledge["plan"] == initial["plan"]


def test_product_filter(workspace):
    app = workspace
    sid = app.new_session()["id"]
    result = ask(app, sid, "Оставь только продукт POS")
    assert any(f["field"] == "product" and f["value"] == "POS" for f in result["plan"]["filters"])


def test_numeric_filter(workspace):
    app = workspace
    sid = app.new_session()["id"]
    result = ask(app, sid, "Оставь кредиты со скорбаллом ниже 500")
    assert any(
        f["field"] == "score" and f["op"] == "lt" and f["value"] == 500
        for f in result["plan"]["filters"]
    )


def test_calendar_window(workspace):
    app = workspace
    sid = app.new_session()["id"]
    ask(app, sid, "Покажи календарную динамику остатка основного долга")
    result = ask(app, sid, "Оставь последние три доступных месяца")
    assert result["plan"]["view"] == "calendar"
    assert result["plan"]["period_from"] == "2026-04-01"
    assert result["plan"]["period_to"] == "2026-06-01"


def test_null_salary_count(workspace):
    app = workspace
    initial = app.new_session()
    result = ask(
        app,
        initial["id"],
        "Сколько кредитов в текущей выборке имеют NULL в зарплате? Не путай NULL и ноль.",
    )
    assert result["kind"] == "sql"
    values = list(result["data"]["rows"][0].values())
    assert values == [sum(row["monthly_salary"] is None for row in app.engine.loans)]
    assert result["plan"] == initial["plan"]


def test_explicit_anomaly(workspace):
    app = workspace
    sid = app.new_session()["id"]
    ask(app, sid, "Покажи динамику доли DPD30+ по сумме по отчётным месяцам")
    result = ask(app, sid, "Проверь аномалию: доля DPD30+ по сумме выше 5%, минимум 20 кредитов")
    assert result["kind"] == "anomaly"
    rule = result["report"]["rule"]
    assert rule["op"] == "gt" and rule["threshold"] == 0.05 and rule["min_sample"] == 20


def test_monitor_available_in_new_chat(workspace):
    app = workspace
    sid = app.new_session()["id"]
    filtered = ask(app, sid, "Оставь только POS со скорбаллом ниже 500")
    saved = ask(app, sid, "Сохрани текущий сегмент на мониторинг с именем Низкий скор POS")
    assert saved["kind"] == "monitor"
    sid2 = app.new_session()["id"]
    opened = ask(app, sid2, "Открой мониторинг Низкий скор POS")
    assert opened["plan"]["filters"] == filtered["plan"]["filters"]
    assert opened["plan"]["metrics"] == filtered["plan"]["metrics"]


def test_sequential_segment_research(workspace):
    app = workspace
    sid = app.new_session()["id"]
    ask(app, sid, "Покажи календарную динамику DPD30+ по сумме и плохого остатка DPD30+")
    ask(app, sid, "Разбей по региону")
    age = ask(app, sid, "Убери регион, разбей по возрасту с шагом 10")
    assert [g["field"] for g in age["plan"]["groups"]] == ["borrower_age"]
    bands = ask(
        app,
        sid,
        "Для возраста замени интервалы на: меньше 20, от 20 включительно до 50 не включительно, от 50 включительно",
    )
    assert bands["plan"]["groups"][0]["kind"] == "bands"
    both = ask(app, sid, "Добавь разбивку скорбалла с шагом 100")
    assert {g["field"] for g in both["plan"]["groups"]} == {"borrower_age", "score"}
    final = ask(app, sid, "Убери группировку по возрасту, скорбалл оставь")
    assert [g["field"] for g in final["plan"]["groups"]] == ["score"]
    assert final["plan"]["view"] == "calendar"
    assert final["plan"]["metrics"] == age["plan"]["metrics"]


def test_thirty_turn_research_with_summary_and_knowledge(workspace):
    app = workspace
    sid = app.new_session()["id"]
    messages = [
        "Покажи календарную динамику остатка и числа активных кредитов",
        "Добавь долю DPD30+ по сумме",
        "Добавь плохой остаток DPD30+",
        "Разбей по регионам",
        "Добавь продукт как второй разрез",
        "Убери только продукт из разрезов",
        "Оставь продукт POS",
        "Добавь фильтр скорбалл ниже 650",
        "Оставь последние 12 доступных месяцев",
        "По каким ключам связаны заявки, выдачи и срезы?",
        "Убери фильтр по скорбаллу",
        "Добавь долю DPD90+ по сумме",
        "Вместо региона разбей по скорбаллу с шагом 100",
        "Добавь регион как второй разрез",
        "Убери только регион из разрезов",
        "Добавь число активных кредитов",
        "Как определяется активный кредит?",
        "Оставь последние шесть доступных месяцев",
        "Убери фильтр по продукту",
        "Оставь только доли DPD30+ и DPD90+ по сумме",
        "Добавь суммы плохого остатка DPD30+ и DPD90+",
        "Оставь продукт POS",
        "Добавь разрез по региону",
        "Убери только скорбалл из разрезов",
        "Добавь остаток портфеля",
        "Чем DPD30+ по сумме отличается от DPD30+ по количеству?",
        "Добавь число активных кредитов",
        "Оставь последние три доступных месяца",
        "Добавь продукт как второй разрез",
        "Убери только продукт из разрезов",
    ]
    for index, message in enumerate(messages):
        before = app.session(sid)["plan"]
        result = ask(app, sid, message)
        if index in {9, 16, 25}:
            assert result["kind"] == "knowledge" and result["sources"]
            assert result["plan"] == before
        else:
            assert result["kind"] == "analysis"
            assert result["plan"]["view"] == "calendar"
    state = app.session(sid)
    assert len(state["history"]) == 60 and state["summary"]
    assert [g["field"] for g in state["plan"]["groups"]] == ["region"]
    assert state["plan"]["period_from"] == "2026-04-01"
    assert set(state["plan"]["metrics"]) == {
        "dpd30_balance_rate",
        "dpd90_balance_rate",
        "dpd30_principal_balance",
        "dpd90_principal_balance",
        "portfolio_principal_balance",
        "active_loan_count",
    }
    assert any(f["field"] == "product" and f["value"] == "POS" for f in state["plan"]["filters"])
    assert any(
        e["kind"] == "llm" and e.get("stage") == "summary" for e in app.inspect(sid)["traces"]
    )


def test_monthly_axis_and_vintage_use_planning_cards(workspace):
    app = workspace
    sid = app.new_session()["id"]
    calendar = ask(app, sid, "Покажи остаток портфеля и число активных кредитов помесячно")
    assert calendar["kind"] == "analysis"
    assert calendar["plan"]["view"] == "calendar"
    assert set(calendar["plan"]["metrics"]) == {"portfolio_principal_balance", "active_loan_count"}
    assert calendar["plan"]["groups"] == []
    vintage = ask(app, sid, "Теперь покажи винтажи с числом выдач и NPL30+ на MOB4")
    assert vintage["kind"] == "analysis"
    assert vintage["plan"]["view"] == "vintage"
    assert set(vintage["plan"]["metrics"]) == {"issued_loan_count", "npl30_4mob"}
    assert vintage["plan"]["groups"] == []
    cards = [event for event in app.inspect(sid)["traces"] if event["kind"] == "planning_knowledge"]
    assert cards and all(card["revision"] for event in cards for card in event["cards"])


def test_segment_ranking_and_independent_slot_edits(workspace):
    from portfolio.data import add_month

    app = workspace
    sid = app.new_session()["id"]
    first = ask(app, sid, "Покажи только NPL30+ на MOB4")
    assert first["plan"]["metrics"] == ["npl30_4mob"]
    ranked = ask(app, sid, "Найди худшие сегменты по возрасту за последние 6 винтажей")
    plan = ranked["plan"]
    assert plan["view"] == "segments" and plan["metrics"] == ["npl30_4mob"]
    assert plan["rank_metric"] == "npl30_4mob" and plan["top_n"] is None
    assert [g["field"] for g in plan["groups"]] == ["borrower_age"]
    assert plan["period_from"] == add_month(plan["period_to"], -5)
    joint = ask(app, sid, "Добавь скорбалл с шагом 100, возраст сохрани")
    assert {g["field"] for g in joint["plan"]["groups"]} == {"borrower_age", "score"}
    assert next(g for g in joint["plan"]["groups"] if g["field"] == "score")["width"] == 100
    removed = ask(app, sid, "Убери только возраст из разрезов, скорбалл оставь")
    assert [g["field"] for g in removed["plan"]["groups"]] == ["score"]
    for key in ("view", "metrics", "period_from", "period_to", "rank_metric"):
        assert removed["plan"][key] == plan[key]


def test_comparison_parameters_preserve_analytical_slots(workspace):
    from portfolio.data import add_month

    app = workspace
    sid = app.new_session()["id"]
    initial = ask(app, sid, "Покажи только долю DPD30+ по сумме по отчётным месяцам")
    compared = ask(
        app, sid, "Сравни текущую долю DPD30+ по сумме с тремя месяцами ранее, в процентных пунктах"
    )
    assert compared["kind"] == "comparison"
    assert compared["plan"] == initial["plan"]
    data = compared["data"]
    assert data["from"] == add_month(data["to"], -3)
    assert (
        next(c for c in data["columns"] if c["id"] == "dpd30_balance_rate")["unit"]
        == "percentage_points"
    )


def test_repeated_removal_with_ui_view_change(workspace):
    from portfolio.contracts import Plan

    app = workspace
    sid = app.new_session()["id"]
    first = ask(app, sid, "Покажи только доли DPD30+ и DPD60+ по сумме")
    assert "dpd60_balance_rate" in first["plan"]["metrics"]
    removed = ask(app, sid, "Убери DPD60+")
    repeated = ask(app, sid, "Убери DPD60+")
    assert repeated["plan"] == removed["plan"]
    changed = Plan.model_validate(repeated["plan"]).model_copy(update={"view": "segments"})
    app.analyze(sid, changed)
    final = ask(app, sid, "Убери DPD60+")
    assert final["plan"] == changed.model_dump()
