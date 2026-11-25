"""Scenario-level tests invoke the same application boundary as the UI."""

from datetime import UTC, datetime, timedelta

import pytest
from conftest import ScriptedProvider, analysis, turn

from portfolio.anomalies import evaluate
from portfolio.contracts import Plan, Rule
from portfolio.data import Repository
from portfolio.demo import bundles
from portfolio.service import Application


def test_first_question_age_then_joint_score_vintage_and_knowledge_return(app):
    sid = app.new_session()["id"]
    # No preliminary 'show overview' request is required.
    turn(
        app,
        sid,
        "Разбей по региону",
        analysis([{"type": "group", "mode": "replace", "groups": [{"field": "region"}]}]),
    )
    state = app.session(sid)["plan"]
    assert state["metrics"] == app.engine.overview().metrics
    turn(
        app,
        sid,
        "Покажи динамику",
        analysis(
            [
                {"type": "view", "view": "calendar"},
                {
                    "type": "metrics",
                    "mode": "replace",
                    "ids": app.repo.catalog.data["presets"]["portfolio"]["metrics"],
                },
            ]
        ),
    )
    turn(
        app,
        sid,
        "Вместо региона возраст",
        analysis(
            [
                {
                    "type": "group",
                    "mode": "replace",
                    "groups": [{"field": "borrower_age", "kind": "bucket", "width": 10}],
                }
            ]
        ),
    )
    turn(
        app,
        sid,
        "До 20, от 20 до 50, от 50",
        {"kind": "reply", "message": "20 — в средней, 50 — в старшей?"},
    )
    turn(
        app,
        sid,
        "Да",
        analysis(
            [
                {
                    "type": "group",
                    "mode": "add",
                    "groups": [
                        {
                            "field": "borrower_age",
                            "kind": "bands",
                            "bands": [
                                {"label": "<20", "upper": 20},
                                {"label": "20–49", "lower": 20, "upper": 50},
                                {"label": "50+", "lower": 50},
                            ],
                        }
                    ],
                }
            ]
        ),
    )
    turn(
        app,
        sid,
        "Теперь добавь скор с шагом 100",
        analysis(
            [
                {
                    "type": "group",
                    "mode": "add",
                    "groups": [{"field": "score", "kind": "bucket", "width": 100}],
                }
            ]
        ),
    )
    assert len(app.session(sid)["plan"]["groups"]) == 2
    before = app.session(sid)["plan"]
    doc = turn(
        app,
        sid,
        "Как рассчитывается DPD?",
        {"kind": "knowledge", "query": "DPD доля основной долг знаменатель"},
    )
    assert doc["sources"] and all(
        "semantic" in source and "rrf" in source for source in doc["sources"]
    )
    assert app.session(sid)["plan"] == before
    turn(
        app,
        sid,
        "Убери возраст и добавь группы винтажей",
        analysis(
            [
                {"type": "group", "mode": "remove", "fields": ["borrower_age"]},
                {
                    "type": "group",
                    "mode": "add",
                    "groups": [
                        {
                            "field": "origination_date",
                            "kind": "bands",
                            "bands": [
                                {"label": "до 2025", "upper": "2025-01-01"},
                                {"label": "с 2025", "lower": "2025-01-01"},
                            ],
                        }
                    ],
                },
            ]
        ),
    )
    plan = app.session(sid)["plan"]
    assert plan["view"] == "calendar"
    assert [g["field"] for g in plan["groups"]] == ["score", "origination_date"]
    result = app.current_results[sid]
    assert all("score" in r and "origination_date" in r for r in result["rows"])


def test_invalid_batch_preserves_accepted_analysis_and_does_not_save(app):
    sid = app.new_session()["id"]
    before = app.session(sid)["plan"]
    result = app.turn(
        sid,
        "Несуществующая метрика",
        {
            "kind": "analysis",
            "actions": [
                {
                    "type": "filter",
                    "mode": "set",
                    "field": "product",
                    "conditions": [{"field": "product", "op": "eq", "value": "POS"}],
                },
                {"type": "metrics", "mode": "add", "ids": ["not_registered"]},
            ],
        },
    )
    assert result["kind"] == "error"
    assert app.session(sid)["plan"] == before
    assert app.repo.objects("monitor") == []


def test_sql_count_clients_nulls_and_context_do_not_replace_analysis(app):
    sid = app.new_session()["id"]
    turn(
        app,
        sid,
        "Оставь POS",
        analysis(
            [
                {
                    "type": "filter",
                    "mode": "set",
                    "field": "product",
                    "conditions": [{"field": "product", "op": "eq", "value": "POS"}],
                }
            ]
        ),
    )
    before = app.session(sid)["plan"]
    result = turn(
        app,
        sid,
        "Сколько уникальных клиентов?",
        {
            "kind": "sql",
            "sql": "SELECT COUNT(DISTINCT customer_id) AS clients FROM loans",
            "explanation": "Уникальные клиенты текущего сегмента",
        },
    )
    loans = [r for r in app.engine.loans if r["product"] == "POS"]
    assert result["data"]["rows"][0]["clients"] == len({r["customer_id"] for r in loans})
    result = turn(
        app,
        sid,
        "Сколько NULL и нулей в зарплате?",
        {
            "kind": "sql",
            "sql": "SELECT SUM(monthly_salary IS NULL) AS missing, SUM(monthly_salary=0) AS zeros FROM loans",
            "explanation": "Пропуски и нули",
        },
    )
    assert result["data"]["rows"][0]["missing"] == sum(r["monthly_salary"] is None for r in loans)
    assert result["data"]["rows"][0]["zeros"] == sum(r["monthly_salary"] == 0 for r in loans)
    assert app.session(sid)["plan"] == before
    assert app.session(sid)["sql_context"]["sql"].startswith("SELECT")


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM loans",
        "SELECT 1; DROP TABLE loans",
        "PRAGMA table_info(loans)",
        "SELECT load_extension('/tmp/x')",
        "SELECT * FROM sqlite_master",
        "SELECT 'unterminated",
        "SELECT SUM(principal_balance) FROM monthly",
        "SELECT randomblob(100000000)",
        "WITH x AS (SELECT * FROM loans) DELETE FROM loans",
    ],
)
def test_sql_rejects_writes_files_metadata_and_risk_components(app, sql):
    with pytest.raises(ValueError):
        app.sql.run(sql, app.engine.overview())


def test_monitor_survives_restart_and_recalculates_on_upload(app, tmp_path):
    sid = app.new_session()["id"]
    turn(
        app,
        sid,
        "Динамика POS",
        analysis(
            [
                {"type": "view", "view": "calendar"},
                {
                    "type": "metrics",
                    "mode": "replace",
                    "ids": ["dpd30_balance_rate", "dpd30_principal_balance"],
                },
                {
                    "type": "filter",
                    "mode": "set",
                    "field": "product",
                    "conditions": [{"field": "product", "op": "eq", "value": "POS"}],
                },
            ]
        ),
    )
    turn(app, sid, "Поставь на мониторинг", {"kind": "monitor", "action": "save", "name": "POS"})
    before = app.monitors()[0]["evaluation"]["analysis"]["revision"]
    app.upload(bundles(app.repo.catalog, count=96)["2026-08-01"])
    after = app.monitors()[0]["evaluation"]["analysis"]
    assert after["revision"] > before and after["coverage"] == "2026-08-31"
    assert after["rows"][-1]["period"] == "2026-08-01"
    repo = Repository(tmp_path / "portfolio.sqlite", app.repo.catalog)
    restarted = Application(repo, ScriptedProvider())
    assert restarted.repo.objects("monitor")[0]["name"] == "POS"
    assert restarted.session(sid)["plan"]["filters"][0]["value"] == "POS"
    restarted.recalculate()
    assert restarted.monitors()[0]["evaluation"]["analysis"]["coverage"] == "2026-08-31"
    result = restarted.turn(
        sid, "Удалить мониторинг", {"kind": "monitor", "action": "delete", "name": "POS"}
    )
    assert result["kind"] == "monitor" and restarted.monitors() == []


def test_consecutive_growth_needs_four_adjacent_points_and_default_t_interval():
    class FakeEngine:
        def __init__(self, values, status="AVAILABLE"):
            self.values, self.status = values, status

        def run(self, plan):
            return {
                "rows": [
                    {
                        "period": f"2025-{i + 1:02d}-01",
                        "_evidence": {"risk": {"value": v, "sample": 300, "status": self.status}},
                    }
                    for i, v in enumerate(self.values)
                ],
                "coverage": "2025-12-31",
                "revision": 1,
            }

    plan = Plan(metrics=["risk"])
    rule = Rule(metric="risk", op="consecutive_increase", steps=3)
    report = evaluate(FakeEngine([1, 2, 3]), plan, rule)
    assert report["rows"][0]["status"] == "INSUFFICIENT_DATA"
    report = evaluate(FakeEngine([1, 2, 3, 4]), plan, rule)
    assert report["rows"][0]["flag"] is True
    report = evaluate(FakeEngine([1, 2, 3, 4], "PRELIMINARY"), plan, rule)
    assert report["rows"][0]["status"] == "INSUFFICIENT_DATA"


def test_t_interval_excludes_current_month_and_needs_twelve_history_values():
    class FakeEngine:
        def __init__(self, n):
            self.n = n

        def run(self, plan):
            from portfolio.data import add_month

            return {
                "rows": [
                    {
                        "period": add_month("2024-01-01", i),
                        "_evidence": {
                            "risk": {
                                "value": 0.1 if i < 12 else 0.9,
                                "sample": 300,
                                "status": "AVAILABLE",
                            }
                        },
                    }
                    for i in range(self.n)
                ],
                "coverage": "2025-01-31",
                "revision": 1,
            }

    plan = Plan(metrics=["risk"])
    rule = Rule(metric="risk", op="ci_mean")
    result = evaluate(FakeEngine(13), plan, rule, "student_t_95")
    report = result["rows"][0]
    assert report["lower"] == pytest.approx(0.1)
    assert len(result["chart"]) == 13
    assert result["chart"][0]["status"] == "INSUFFICIENT_DATA"
    assert result["chart"][-1] == report
    assert report["flag"] is True
    assert report["mean"] == pytest.approx(0.1)
    assert report["upper"] == pytest.approx(0.1)
    assert (
        evaluate(FakeEngine(12), plan, rule, "student_t_95")["rows"][0]["status"]
        == "INSUFFICIENT_DATA"
    )


def test_retention_150_days_clear_removes_checkpoints_and_traces_not_monitors(app):
    moment = datetime(2026, 10, 27, tzinfo=UTC)
    app.clock = lambda: moment
    sid = app.new_session()["id"]
    turn(
        app,
        sid,
        "Разрез по региону",
        analysis([{"type": "group", "mode": "replace", "groups": [{"field": "region"}]}]),
    )
    turn(app, sid, "Сохранить мониторинг", {"kind": "monitor", "action": "save", "name": "Регионы"})
    assert app.graph.get_state({"configurable": {"thread_id": sid}}).values
    app.clock = lambda: moment + timedelta(days=149)
    app.retention()
    assert app.session(sid)
    app.clock = lambda: moment + timedelta(days=151)
    app.retention()
    with pytest.raises(ValueError):
        app.session(sid)
    assert (
        app.repo.db.execute("SELECT COUNT(*) FROM traces WHERE session_id=?", (sid,)).fetchone()[0]
        == 0
    )
    assert app.graph.get_state({"configurable": {"thread_id": sid}}).values == {}
    assert app.repo.objects("monitor")


def test_long_professional_dialogue_compacts_history_without_losing_exact_scope(app):
    sid = app.new_session()["id"]
    steps = [
        (
            "Разбей по региону",
            analysis([{"type": "group", "mode": "replace", "groups": [{"field": "region"}]}]),
        ),
        (
            "Только POS",
            analysis(
                [
                    {
                        "type": "filter",
                        "mode": "set",
                        "field": "product",
                        "conditions": [{"field": "product", "op": "eq", "value": "POS"}],
                    }
                ]
            ),
        ),
        (
            "Добавь скор ниже 650",
            analysis(
                [
                    {
                        "type": "filter",
                        "mode": "set",
                        "field": "score",
                        "conditions": [{"field": "score", "op": "lt", "value": 650}],
                    }
                ]
            ),
        ),
    ]
    # A varied sequence of explicit changes to groups, metrics, windows and methods.
    for field in ["region", "borrower_age", "score", "monthly_salary"]:
        g = {"field": field}
        if field != "region":
            g.update(
                kind="bucket", width=app.repo.catalog.public()["default_buckets"][field]["width"]
            )
        steps.extend(
            [
                (
                    "Сделай разрез по " + field,
                    analysis([{"type": "group", "mode": "replace", "groups": [g]}]),
                ),
                (
                    "Добавь количество выдач",
                    analysis([{"type": "metrics", "mode": "add", "ids": ["issued_loan_count"]}]),
                ),
                (
                    "Только сумма выдач",
                    analysis([{"type": "metrics", "mode": "replace", "ids": ["issued_amount"]}]),
                ),
                (
                    "Добавь NPL30+@4",
                    analysis([{"type": "metrics", "mode": "add", "ids": ["npl30_4mob"]}]),
                ),
                (
                    "Как считается NPL30@4?",
                    {"kind": "knowledge", "query": "NPL30 MOB4 исходная сумма знаменатель"},
                ),
                (
                    "Последние шесть месяцев выдачи",
                    analysis([{"type": "window", "last_months": 6}]),
                ),
                ("Верни всю историю", analysis([{"type": "window"}])),
                ("Покажи предварительные", analysis([{"type": "options", "mature_only": False}])),
            ]
        )
    for phrase, request in steps:
        turn(app, sid, phrase, request)
    state = app.session(sid)
    assert len(steps) == 35
    assert len(state["history"]) == 70
    assert state["summarized_count"] > 0
    assert len(app.provider.payloads[-1]["history"]) <= 16
    assert state["summary"]
    assert state["plan"]["filters"] == [
        {"field": "product", "op": "eq", "value": "POS"},
        {"field": "score", "op": "lt", "value": 650},
    ]
    assert state["plan"]["metrics"] == ["issued_amount", "npl30_4mob"]
    assert state["plan"]["period_from"] is None


def test_comparison_ranks_actual_delta_and_preserves_main_scope(app):
    sid = app.new_session()["id"]
    turn(
        app,
        sid,
        "Динамика по регионам",
        analysis(
            [
                {"type": "view", "view": "calendar"},
                {
                    "type": "metrics",
                    "mode": "replace",
                    "ids": ["dpd30_balance_rate", "dpd30_principal_balance"],
                },
                {"type": "group", "mode": "replace", "groups": [{"field": "region"}]},
            ]
        ),
    )
    before = app.session(sid)["plan"]
    result = turn(
        app,
        sid,
        "Какие регионы ухудшились за 3 месяца?",
        {"kind": "comparison", "months_back": 3, "rank_metric": "dpd30_principal_balance"},
    )
    data = result["data"]
    assert data["from"] == "2026-03-01" and data["to"] == "2026-06-01"
    assert app.session(sid)["plan"] == before
    valid = [r for r in data["rows"] if r["status"] == "AVAILABLE"]
    assert [r["dpd30_principal_balance"] for r in valid] == sorted(
        [r["dpd30_principal_balance"] for r in valid], reverse=True
    )
    for row in valid:
        assert row["dpd30_balance_rate"] == pytest.approx(
            row["dpd30_balance_rate:end"] - row["dpd30_balance_rate:start"]
        )
    result = turn(
        app,
        sid,
        "Только база не меньше 10000 на обеих датах",
        {"kind": "comparison", "months_back": 3, "min_sample": 10000},
    )
    assert all(r["status"] == "INSUFFICIENT_DATA" for r in result["data"]["rows"])


@pytest.mark.parametrize(
    "op,values,threshold,expected",
    [
        ("crosses_above", [0.1, 0.3], 0.2, True),
        ("crosses_above", [0.3, 0.4], 0.2, False),
        ("crosses_below", [0.3, 0.1], 0.2, True),
        ("gte", [0.2], 0.2, True),
        ("absolute_increase_gt", [0.1, 0.15], 0.04, True),
        ("relative_increase_gt", [0.1, 0.15], 0.4, True),
        ("relative_increase_gt", [0, 0.15], 0.4, None),
    ],
)
def test_explicit_anomaly_conditions_override_default(op, values, threshold, expected):
    class FakeEngine:
        def run(self, plan):
            return {
                "rows": [
                    {
                        "period": f"2025-{i + 1:02d}-01",
                        "_evidence": {"risk": {"value": v, "sample": 100, "status": "AVAILABLE"}},
                    }
                    for i, v in enumerate(values)
                ],
                "coverage": "2025-02-28",
                "revision": 1,
            }

    rule = Rule(metric="risk", op=op, steps=1, threshold=threshold)
    report = evaluate(FakeEngine(), Plan(metrics=["risk"]), rule, "student_t_95")
    assert report["rows"][0]["flag"] is expected


def test_successful_request_after_invalid_proposal_uses_accepted_scope(app):
    sid = app.new_session()["id"]
    result = app.turn(
        sid,
        "Неверный пакет",
        {
            "kind": "analysis",
            "actions": [
                {
                    "type": "filter",
                    "mode": "set",
                    "field": "product",
                    "conditions": [{"field": "product", "op": "eq", "value": "POS"}],
                },
                {"type": "metrics", "mode": "add", "ids": ["missing"]},
            ],
        },
    )
    assert result["kind"] == "error"
    result = turn(
        app,
        sid,
        "Теперь по регионам",
        analysis([{"type": "group", "mode": "replace", "groups": [{"field": "region"}]}]),
    )
    assert result["plan"]["filters"] == []
    assert [g["field"] for g in result["plan"]["groups"]] == ["region"]


def test_saved_rule_uses_exact_definition_and_pins_metric_version(app):
    sid = app.new_session()["id"]
    turn(
        app,
        sid,
        "Динамика риска",
        analysis(
            [
                {"type": "view", "view": "calendar"},
                {"type": "metrics", "mode": "replace", "ids": ["dpd30_balance_rate"]},
            ]
        ),
    )
    turn(
        app,
        sid,
        "Сохранить сегмент",
        {"kind": "monitor", "action": "save", "name": "Весь портфель"},
    )
    turn(
        app,
        sid,
        "Проверять явный порог",
        {
            "kind": "anomaly",
            "action": "save_rule",
            "name": "Порог",
            "rule": {
                "metric": "dpd30_balance_rate",
                "op": "gt",
                "threshold": 0.01,
                "min_sample": 1,
            },
        },
    )
    saved = app.repo.get("rule", "Порог")["value"]
    assert saved["condition"]["threshold"] == 0.01
    assert saved["metric_version"] == "1.0"
    result = turn(app, sid, "Проверь мониторинги", {"kind": "anomaly", "action": "check_monitors"})
    assert len(result["reports"]) == 1
    report = result["reports"][0]["report"]
    assert report["rule"]["op"] == "gt"
    assert report["rows"][0]["flag"] is True


def test_monitor_baseline_survives_refresh_and_is_deleted_with_monitor(app):
    sid = app.new_session()["id"]
    result = app.turn(
        sid,
        "Поставь на мониторинг: растёт риск",
        {"kind": "monitor", "action": "save", "name": "Риск", "comment": "растёт риск"},
    )
    assert result["kind"] == "monitor"
    baseline = app.repo.get("monitor", "Риск")["value"]["baseline"]
    assert baseline["comment"] == "растёт риск"
    assert baseline["coverage"] == "2026-06-30" and baseline["rows"]
    app.upload(bundles(app.repo.catalog, count=96)["2026-08-01"])
    assert app.repo.get("monitor", "Риск")["value"]["baseline"] == baseline
    assert app.monitors()[0]["evaluation"]["analysis"]["coverage"] == "2026-08-31"
    app.turn(sid, "Удалить мониторинг", {"kind": "monitor", "action": "delete", "name": "Риск"})
    assert app.repo.objects("monitor") == []
    assert not any(
        '"baseline"' in row[0] for row in app.repo.db.execute("SELECT value FROM traces")
    )


def test_large_result_has_bounded_prompt_without_losing_evidence(app):
    import json

    sid = app.new_session()["id"]
    plan = Plan(
        view="calendar",
        metrics=app.repo.catalog.data["presets"]["portfolio"]["metrics"],
        groups=[
            {"field": "region"},
            {"field": "product"},
            {"field": "score", "kind": "bucket", "width": 100},
        ],
    )
    result = app.engine.run(plan)
    state = app.session(sid)
    state["plan"] = plan.model_dump()
    app._save_session(state)
    app.current_results[sid] = result
    payload = app._payload(sid, "Добавь метрику")
    assert "POS" in payload["field_values"]["product"]["values"]
    assert all(len(item["values"]) <= 20 for item in payload["field_values"].values())
    preview = payload["current_result"]
    assert len(json.dumps(preview, ensure_ascii=False)) < 12000
    assert preview["total_groups"] >= len(preview["rows"])
    assert all("_evidence" in row for row in result["rows"])


def test_direct_session_and_analysis_share_ui_state_contract(app):
    session = app.new_session()
    sid = session["id"]
    assert session["analysis"]["rows"]
    assert app.current_results[sid] == session["analysis"]
    assert "analysis" not in app.session(sid)
    plan = Plan.model_validate(session["plan"])
    plan = Plan.model_validate(plan.model_dump() | {"groups": [{"field": "region"}]})
    result = app.analyze(sid, plan, expected_revision=0)
    assert result["session_revision"] == 1
    assert result["plan"] == app.session(sid)["plan"]
    assert result["analysis"] == app.current_results[sid]
    assert all("region" in row for row in result["analysis"]["rows"])
    with pytest.raises(ValueError, match="уже изменился"):
        app.analyze(sid, plan, expected_revision=0)
    invalid = plan.model_copy(update={"metrics": ["not_a_metric"]})
    with pytest.raises(ValueError, match="Неизвестная метрика"):
        app.analyze(sid, invalid, expected_revision=1)
    assert app.session(sid)["revision"] == 1
    assert app.current_results[sid] == result["analysis"]


def test_anomaly_followup_changes_groups_without_losing_rule(app):
    sid = app.new_session()["id"]
    app.analyze(
        sid,
        Plan(
            view="calendar",
            metrics=["dpd30_balance_rate", "dpd30_principal_balance"],
            groups=[{"field": "region"}],
        ),
    )
    first = turn(
        app,
        sid,
        "Проверь аномалии",
        {
            "kind": "anomaly",
            "action": "run",
            "rule": {"metric": "dpd30_balance_rate", "op": "ci_mean", "min_sample": 200},
        },
    )
    result = turn(
        app,
        sid,
        "Вместо региона проверь возраст",
        {
            "kind": "anomaly",
            "action": "run",
            "actions": [
                {
                    "type": "group",
                    "mode": "replace",
                    "groups": [{"field": "borrower_age", "kind": "bucket", "width": 10}],
                }
            ],
        },
    )
    assert result["report"]["rule"] == first["report"]["rule"]
    assert [g["field"] for g in result["plan"]["groups"]] == ["borrower_age"]
    assert app.session(sid)["anomaly_context"]["report"] == result["report"]
    assert (
        app._payload(sid, "Покажи основания")["anomaly_context"]["rule"] == first["report"]["rule"]
    )


def test_comparison_can_add_requested_metric_atomically(app):
    sid = app.new_session()["id"]
    app.analyze(sid, Plan(view="calendar", metrics=["dpd30_balance_rate"]))
    result = turn(
        app,
        sid,
        "Добавь плохую сумму и сравни",
        {
            "kind": "comparison",
            "months_back": 3,
            "metrics": ["dpd30_balance_rate", "dpd30_principal_balance"],
            "actions": [{"type": "metrics", "mode": "add", "ids": ["dpd30_principal_balance"]}],
        },
    )
    assert result["plan"]["metrics"] == ["dpd30_balance_rate", "dpd30_principal_balance"]
    assert "dpd30_principal_balance" in result["data"]["rows"][0]


def test_comparison_filters_joint_deterioration_without_changing_population(app):
    sid = app.new_session()["id"]
    app.analyze(
        sid,
        Plan(
            view="calendar",
            metrics=["dpd30_balance_rate", "dpd30_principal_balance"],
            groups=[{"field": "region"}],
        ),
    )
    before = app.session(sid)["plan"]
    result = turn(
        app,
        sid,
        "Только ухудшившиеся",
        {
            "kind": "comparison",
            "months_back": 3,
            "conditions": [{"field": "dpd30_balance_rate", "op": "gt", "value": 2}],
        },
    )
    assert result["data"]["rows"] == []
    assert result["plan"] == before


def test_empty_analysis_recomputes_current_slots_after_upload(app):
    sid = app.new_session()["id"]
    before = app.session(sid)["plan"]
    app.upload(bundles(app.repo.catalog, count=96)["2026-08-01"])
    result = turn(app, sid, "Покажи текущую динамику", {"kind": "analysis", "actions": []})
    assert result["plan"] == before
    assert result["analysis"]["coverage"] == "2026-08-31"


def test_idempotent_view_preserves_existing_calendar_window(app):
    sid = app.new_session()["id"]
    app.analyze(
        sid,
        Plan(
            view="calendar",
            metrics=["dpd30_balance_rate"],
            period_from="2025-07-01",
            period_to="2026-06-01",
        ),
    )
    result = turn(
        app,
        sid,
        "Продолжим динамику",
        {"kind": "analysis", "actions": [{"type": "view", "view": "calendar"}]},
    )
    assert result["plan"]["period_from"] == "2025-07-01"
    assert result["plan"]["period_to"] == "2026-06-01"


def test_comparison_can_read_additional_registered_metrics_without_mutating_slots(app):
    sid = app.new_session()["id"]
    app.analyze(sid, Plan(view="calendar", metrics=["dpd30_balance_rate"]))
    before = app.session(sid)["plan"]
    result = turn(
        app,
        sid,
        "Сравни долю и плохой остаток",
        {
            "kind": "comparison",
            "metrics": ["dpd30_balance_rate", "dpd30_principal_balance"],
            "months_back": 3,
        },
    )
    assert result["plan"] == before
    assert result["data"]["rows"]
    assert "dpd30_principal_balance:end" in result["data"]["rows"][0]


def test_model_sql_error_is_audited_and_corrected_once(app):
    sid = app.new_session()["id"]
    before = app.session(sid)["plan"]
    app.provider.queue.extend(
        [
            {
                "kind": "sql",
                "sql": "SELECT COUNT(*) \\n FROM loans",
                "explanation": "Число кредитов",
            },
            {
                "kind": "sql",
                "sql": "SELECT COUNT(*) AS n FROM loans",
                "explanation": "Число кредитов",
            },
        ]
    )
    result = app.turn(sid, "Сколько кредитов в выборке?")
    assert result["kind"] == "sql"
    assert result["data"]["rows"] == [{"n": len(app.repo.records("loans"))}]
    assert result["plan"] == before
    assert app.provider.payloads[-1]["validation_error"]
    failed = [event for event in app.inspect(sid)["traces"] if event.get("status") == "failed"]
    assert failed and failed[-1]["arguments"]["sql"] == "SELECT COUNT(*) \\n FROM loans"


def test_monitor_metric_edits_preserve_unaffected_metrics_and_baseline(app):
    from copy import deepcopy

    sid = app.new_session()["id"]
    plan = Plan(view="calendar", metrics=["portfolio_principal_balance", "dpd30_balance_rate"])
    app.analyze(sid, plan)
    turn(
        app,
        sid,
        "Сохранить",
        {
            "kind": "monitor",
            "action": "save",
            "name": "Risk",
            "metrics": list(reversed(plan.metrics)),
        },
    )
    assert app.repo.get("monitor", "Risk")["value"]["plan"]["metrics"] == plan.metrics
    baseline = deepcopy(app.repo.get("monitor", "Risk")["value"]["baseline"])
    turn(
        app,
        sid,
        "Добавить показатель",
        {
            "kind": "monitor",
            "action": "update",
            "name": "Risk",
            "metric_operation": "add",
            "metrics": ["dpd90_balance_rate"],
        },
    )
    saved = app.repo.get("monitor", "Risk")["value"]
    assert set(saved["plan"]["metrics"]) == set(plan.metrics + ["dpd90_balance_rate"])
    turn(
        app,
        sid,
        "Убрать показатель",
        {
            "kind": "monitor",
            "action": "update",
            "name": "Risk",
            "metric_operation": "remove",
            "metrics": ["dpd30_balance_rate"],
        },
    )
    saved = app.repo.get("monitor", "Risk")["value"]
    assert saved["plan"]["metrics"] == ["portfolio_principal_balance", "dpd90_balance_rate"]
    assert saved["baseline"] == baseline
    assert app.session(sid)["plan"] == plan.model_dump()


def test_period_threshold_selects_points_but_preserves_segment_history(app):
    from portfolio.anomalies import evaluate
    from portfolio.contracts import Group, Plan, Rule

    plan = Plan(view="calendar", metrics=["dpd30_balance_rate"], groups=[Group(field="region")])
    rule = Rule(metric="dpd30_balance_rate", op="gt", threshold=0.05, min_sample=20, scope="period")
    source = app.engine.run(plan)
    expected = [
        r
        for r in source["rows"]
        if r["_evidence"][rule.metric]["status"] == "AVAILABLE"
        and r["_evidence"][rule.metric]["sample"] >= 20
        and r[rule.metric] is not None
        and r[rule.metric] > 0.05
    ]
    report = evaluate(app.engine, plan, rule)
    assert report["analysis"]["rows"] == expected
    regions = {r["region"] for r in expected}
    assert report["chart_analysis"]["rows"] == [r for r in source["rows"] if r["region"] in regions]
    assert len({r["date"] for r in report["rows"]}) > 1
