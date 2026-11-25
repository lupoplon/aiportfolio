"""Scripted offline planning inputs for the published dialogue demonstrations.

This is not production NLP and does not read expected outputs. Each script is
an explicit proposed plan; all values/evidence come from Application execution.
"""

from collections import deque

from portfolio.contracts import validate_request


class ScriptedPlanner:
    available = True
    model = "offline-scripted-planner"

    def __init__(self):
        self.queue = deque()
        self.payloads = []

    def propose(self, payload):
        self.payloads.append(payload)
        if not self.queue:
            raise ValueError("No scripted proposal for this turn")
        return validate_request(self.queue.popleft())

    def summarize(self, history):
        return "Accepted plan and artifact references remain authoritative."

    def embed(self, texts):
        return [[1.0, 0.0] for _ in texts]

    def explain(self, query, documents):
        return documents[0]["title"] if documents else "UNAVAILABLE"


def metric_actions(metric, start=None, end=None):
    actions = [{"type": "metrics", "mode": "replace", "ids": [metric]}]
    if start:
        actions.append({"type": "window", "period_from": start, "period_to": end})
    return actions


def filters(field, *conditions):
    return {
        "type": "filter",
        "mode": "set",
        "field": field,
        "conditions": [{"field": field, "op": op, "value": value} for op, value in conditions],
    }


def script(message, app, sid):
    session = app.session(sid)
    aid = session.get("last_artifact_id")
    artifact = app.archive.artifact(aid) if aid else {}
    chosen = next(
        (
            r
            for r in artifact.get("rows", [])
            if r.get("flag") or r.get("is_consecutive_deterioration")
        ),
        next(iter(artifact.get("rows", [])), {}),
    )
    evidence = {"kind": "segment", "action": "evidence", "analysis_id": aid, "row": 0}
    # Deliberately explicit test scripts: no phrase parser used by the real app.
    scripts = {
        "Покажи approval rate по partner за второй квартал 2026.": {
            "kind": "analysis",
            "actions": metric_actions("approval_rate", "2026-04-01", "2026-06-01")
            + [
                filters("channel", ("eq", "partner")),
                {"type": "group", "mode": "replace", "groups": [{"field": "partner_id"}]},
            ],
        },
        "Разбей по new/repeat и покажи количество заявок.": {
            "kind": "analysis",
            "actions": [
                {"type": "metrics", "mode": "add", "ids": ["application_count"]},
                {"type": "group", "mode": "replace", "groups": [{"field": "new_repeat"}]},
            ],
        },
        "Покажи NPL30@4MOB по зрелым винтажам 2026 года.": {
            "kind": "analysis",
            "actions": metric_actions("npl30_4mob", "2026-01-01", "2026-12-01")
            + [{"type": "options", "mature_only": True}],
        },
        "Оставь только партнёрский канал, ничего остального не меняй.": {
            "kind": "analysis",
            "actions": [filters("channel", ("eq", "partner"))],
        },
        "А теперь score от 500 до 550.": {
            "kind": "analysis",
            "actions": [filters("score", ("gte", 500), ("lt", 550))],
        },
        "Найди аномально плохие сегменты по channel, score, product и new/repeat, только зрелые винтажи, не меньше 200 кредитов.": {
            "kind": "discover_segments",
            "features": ["channel", "score", "product", "new_repeat"],
            "multiple_test_policy": "bonferroni_hoeffding",
        },
        "Покажи числитель, знаменатель и насколько этот сегмент хуже сопоставимых клиентов.": evidence,
        "Сохрани сегмент как risky_partner_low_score и предложи мониторинг.": {
            "kind": "segment",
            "action": "save",
            "analysis_id": aid,
            "name": "risky_partner_low_score",
        },
        "Найди сегменты, где NPL30@4MOB ухудшается три месяца подряд в сопоставимых зрелых когортах.": {
            "kind": "consecutive_deterioration"
        },
        "Покажи месяцы, значения и n по каждому из четырёх наблюдений.": evidence,
        "Создай черновик мониторинга на такое же ухудшение три раза подряд.": {
            "kind": "monitor_rule",
            "action": "draft",
            "rule_type": "consecutive_deterioration",
            "predicate": chosen.get("predicate", []),
        },
        "Что с самыми свежими выдачами? По ним NPL30@4MOB ещё не созрел — ищи ранние сигналы.": {
            "kind": "early_warning"
        },
        "Сравни раннюю просрочку с историческими когортами ровно на таком же MOB.": {
            "kind": "early_warning"
        },
        "Прогнозируй итоговый NPL30@4MOB, если прогностическая модель не подключена.": {
            "kind": "early_warning"
        },
        "Сохрани монитор на наблюдаемый ранний показатель, а не на незрелый NPL.": {
            "kind": "monitor_rule",
            "action": "draft",
            "metric": "first_payment_delay",
            "predicate": chosen.get("predicate", []),
        },
        "Какие партнёры наращивают выдачи, но ухудшают качество? Сравни объём, approval и зрелый NPL.": {
            "kind": "partner_diagnostics"
        },
        "У худшего партнёра проблема во всём потоке или только у новых клиентов со score 500–550?": {
            "kind": "partner_diagnostics",
            "actions": [
                filters("new_repeat", ("eq", "new")),
                filters("score", ("gte", 500), ("lt", 550)),
            ],
        },
        "Сколько там Profit и NPV? Если нет ставок фондирования и cashflows, скажи прямо.": {
            "kind": "economic_availability",
            "metrics": ["Profit", "NPV"],
        },
        "Сохрани только проблемную часть потока и добавь в черновик мониторинга.": {
            "kind": "segment",
            "action": "save",
            "analysis_id": session.get("operator_artifacts", {}).get("partner_diagnostics", aid),
            "name": "problematic_partner_subsegment",
        },
        "Покажи approval rate по partner во втором квартале 2026, как в таблице.": {
            "kind": "analysis",
            "actions": metric_actions("approval_rate", "2026-04-01", "2026-06-01")
            + [filters("channel", ("eq", "partner"))],
        },
        "Поставь monitor на risky_partner_low_score: NPL30@4MOB больше 8%, минимум 200 зрелых кредитов.": {
            "kind": "monitor_rule",
            "action": "draft",
            "segment_id": "risky_partner_low_score",
            "segment_version": 1,
            "threshold": 0.08,
            "min_n": 200,
        },
    }
    if message not in scripts:
        raise ValueError("No offline script for input: " + message)
    return scripts[message]
