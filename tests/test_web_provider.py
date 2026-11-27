"""HTTP integration, OpenAI-compatible transport and typed planner contracts."""

import json
from types import SimpleNamespace

import pytest
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient

from portfolio.contracts import AnalysisRequest, Plan
from portfolio.provider import GigaProvider
from portfolio.web import create_app


@pytest.fixture
def cloud(monkeypatch):
    import httpx
    from openai import OpenAI

    monkeypatch.setenv("GIGACHAT_CLOUD_KEY", "test-key")
    monkeypatch.setenv("EMBEDDING_BACKEND", "local")
    replies, requests, events = [], [], []

    def respond(request):
        requests.append(json.loads(request.content))
        assert replies, "Unexpected model call"
        value = replies.pop(0)
        content = value if isinstance(value, str) else json.dumps(value)
        return httpx.Response(
            200,
            json={
                "id": "test",
                "object": "chat.completion",
                "created": 0,
                "model": "actual-test-model",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": content},
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            },
        )

    provider = GigaProvider(events.append)
    provider.client.close()
    provider.client = OpenAI(
        api_key="test-key",
        base_url="https://example.test/v1",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(respond)),
    )
    yield SimpleNamespace(provider=provider, replies=replies, requests=requests, events=events)
    provider.client.close()


def response_schema(request):
    return json.loads(request["messages"][0]["content"].split("\nСхема ответа: ", 1)[1])


def request_payload(message, before=None, catalog=None):
    from portfolio.config import Catalog

    return {
        "message": message,
        "catalog": catalog or Catalog().public(),
        "accepted_plan": (before or Plan(metrics=["issued_amount"])).model_dump(),
        "history": [],
        "planning_knowledge": [],
    }


def slot_decisions(*changed):
    return {
        key: "change" if key in changed else "keep"
        for key in [
            "view",
            "metrics",
            "filters",
            "groups",
            "window",
            "contribution",
            "ranking",
            "maturity",
            "min_sample",
            "statistics",
        ]
    }


def metric_proposal(cloud, message, before, ids, mode="replace", catalog=None):
    payload = request_payload(message, before, catalog)
    labels = [payload["catalog"]["metrics"][mid]["selection_label"] for mid in ids]
    cloud.replies.extend(
        [
            {"operation": "analysis"},
            slot_decisions("metrics"),
            {"metric_operation": mode},
            {"metric_operation": mode, "metric_names": labels},
        ]
    )
    return cloud.provider.propose(payload)


def test_http_upload_first_analysis_inspector_clear(app):
    with TestClient(create_app(app)) as client:
        assert client.get("/").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        response = client.post("/api/sessions")
        assert response.status_code == 200
        session = response.json()
        assert session["analysis"]["rows"]
        direct = app.new_session()
        assert session["plan"] == direct["plan"]
        assert session["analysis"] == jsonable_encoder(direct["analysis"])
        plan = session["plan"]
        plan["groups"] = [{"field": "region", "kind": "category"}]
        result = client.post(
            "/api/analyze", json={"session_id": session["id"], "plan": plan, "revision": 0}
        )
        assert result.status_code == 200
        assert result.json()["analysis"]["rows"][0].get("region")
        assert result.json() == jsonable_encoder(
            app.analyze(direct["id"], Plan.model_validate(plan), expected_revision=0)
        )
        stale = client.post(
            "/api/analyze", json={"session_id": session["id"], "plan": plan, "revision": 0}
        )
        assert stale.status_code == 400
        data = client.get("/api/sessions/" + session["id"] + "/inspect").json()
        assert data["retention_days"] == 150
        assert "profile" not in data["session"]
        assert client.delete("/api/sessions/" + session["id"]).status_code == 200


def test_openai_client_preserves_closed_response_schema():
    import httpx
    from openai import OpenAI

    schema = AnalysisRequest.model_json_schema()
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "test",
                "object": "chat.completion",
                "created": 0,
                "model": "test",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "{}"},
                    }
                ],
            },
        )

    with OpenAI(
        api_key="test",
        base_url="https://example.test/v1",
        http_client=httpx.Client(transport=httpx.MockTransport(respond)),
    ) as client:
        client.chat.completions.create(
            model="test", messages=[{"role": "system", "content": json.dumps(schema)}]
        )
    supplied = json.loads(requests[0]["messages"][0]["content"])
    assert supplied == schema
    assert supplied["additionalProperties"] is False
    assert "functions" not in requests[0]


def test_provider_counts_actual_usage_and_does_not_invent_local_nlp(cloud):
    cloud.replies.extend(
        [
            {"operation": "analysis"},
            slot_decisions("groups"),
            {"operation": "category"},
            {"groups": {"region": {"kind": "category"}}},
        ]
    )
    result = cloud.provider.propose(request_payload("Разбей по регионам"))
    assert result.kind == "analysis" and result.actions[0].mode == "add"
    assert result.actions[0].groups[0].field == "region"
    calls = [e for e in cloud.events if e["kind"] == "llm"]
    assert len(calls) == 4 and sum(e["usage"]["total_tokens"] for e in calls) == 480
    assert all(e["model"] == "actual-test-model" for e in calls)
    assert not cloud.replies


def test_grounded_answer_rejects_invented_source_and_context_rejected_before_inference(
    cloud, monkeypatch
):
    from portfolio.provider import GroundedAnswer, Operation, ProviderError

    monkeypatch.setattr(
        cloud.provider,
        "_call",
        lambda *a, **k: GroundedAnswer(answer="Текст", source_ids=["invented"]),
    )
    with pytest.raises(ProviderError, match="источник"):
        cloud.provider.explain(
            "Вопрос", [{"id": "actual", "title": "Методика", "revision": "hash"}]
        )
    cloud.provider.context_limit = 100
    with pytest.raises(ProviderError, match="Контекст"):
        cloud.provider._call_once({"message": "Проверка"}, Operation, "route", max_tokens=64)
    assert not cloud.requests


def test_control_choices_use_actual_months_categories_and_money_units(app):
    with TestClient(create_app(app)) as client:
        response = client.get("/api/controls")
        assert response.status_code == 200
        choices = response.json()
        assert choices["months"]["calendar"][-1] == "2026-06-01"
        assert choices["months"]["vintage"][-1] == "2026-06-01"
        assert choices["months"]["calendar"] == sorted(set(choices["months"]["calendar"]))
        assert "POS" in choices["fields"]["product"]["values"]
        assert choices["fields"]["score"]["type"] == "REAL"
        salary = choices["fields"]["monthly_salary"]
        assert salary["minimum"] == 0
        assert salary["maximum"] == 150000  # RUB, not stored kopecks.
        assert choices["max_groups"] == 4


def test_ambiguous_group_action_is_rejected():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        AnalysisRequest.model_validate(
            {
                "kind": "analysis",
                "actions": [
                    {"type": "group", "mode": "replace", "fields": ["region"], "groups": []}
                ],
            }
        )


def test_raw_model_response_is_kept_when_sdk_validation_fails(cloud):
    from portfolio.provider import ProviderError, Summary

    cloud.replies.extend(["SELECT 1", "SELECT 1"])
    with pytest.raises(ProviderError):
        cloud.provider._call({}, Summary, "summary")
    raw = [e for e in cloud.events if e["kind"] == "llm_raw"]
    errors = [e for e in cloud.events if e["kind"] == "llm_error"]
    assert len(raw) == len(errors) == 2
    assert all("SELECT 1" in e["body"] for e in raw)
    assert all(e["validation_errors"] and e["request"]["messages"] for e in errors)
    assert cloud.provider.client._client.event_hooks["response"] == []
    assert "test-key" not in json.dumps(cloud.events)


def test_catalog_identifiers_are_bound_in_model_schema(cloud):
    from portfolio.config import Catalog

    catalog = Catalog().public()
    catalog["metrics"]["renamed_risk"] = catalog["metrics"].pop("dpd30_balance_rate")
    result = metric_proposal(
        cloud,
        "Покажи DPD30+ по сумме",
        Plan(view="calendar", metrics=["active_loan_count"]),
        ["renamed_risk"],
        catalog=catalog,
    )
    assert result.actions[-1].ids == ["renamed_risk"]
    names = response_schema(cloud.requests[-1])["properties"]["metric_names"]["items"]["enum"]
    assert catalog["metrics"]["renamed_risk"]["selection_label"] in names
    assert "dpd30_balance_rate" not in json.dumps(response_schema(cloud.requests[-1]))


def test_sgr_rejects_destructive_replacement_and_retries(cloud, app):
    from portfolio.contracts import Group

    before = Plan(
        metrics=["issued_amount"],
        groups=[Group(field="region"), Group(field="borrower_age", kind="bucket", width=10)],
    )
    cloud.replies.extend(
        [
            {"operation": "analysis"},
            slot_decisions("groups"),
            {"operation": "bands", "band_boundaries": "explicit"},
            {"groups": {"region": {"kind": "category"}}},
            {
                "groups": {
                    "borrower_age": {
                        "kind": "bands",
                        "bands": [{"label": "<20", "upper": 20}, {"label": "20+", "lower": 20}],
                    }
                }
            },
        ]
    )
    request = cloud.provider.propose(
        request_payload("Замени интервалы возраста: меньше 20 и от 20 включительно", before)
    )
    after = app.apply(before, request.actions)
    assert after.groups[0] == before.groups[0]
    assert after.groups[1].kind == "bands"
    assert len([e for e in cloud.events if e["kind"] == "llm_error"]) == 1
    assert (
        len(
            [
                r
                for r in cloud.requests
                if r["messages"][0]["content"].startswith("Шаг: slot_groups")
            ]
        )
        == 2
    )


def test_knowledge_editions_are_selected_by_registration_date(app, tmp_path):
    from portfolio.knowledge import Knowledge

    root = tmp_path / "docs/data-model"
    root.mkdir(parents=True)
    path = root / "credit-portfolio.md"
    path.write_text("# Методика\n## Контракт\nПервая версия описания связей.")
    knowledge = Knowledge(app.repo, app.provider, tmp_path)
    import pytest

    with pytest.raises(ValueError, match="индекс"):
        knowledge.search("связей")
    knowledge.refresh()
    date = app.repo.db.execute(
        "SELECT valid_from FROM knowledge_editions WHERE valid_to IS NULL"
    ).fetchone()[0]
    path.write_text("# Методика\n## Контракт\nВторая версия описания связей.")
    knowledge.refresh()
    app.provider.embedding_model = "new-test-embedding-model"
    knowledge.refresh()
    old = knowledge.search("связей", as_of=date)
    from datetime import datetime, timedelta, timezone

    local_date = datetime.fromisoformat(date).astimezone(timezone(timedelta(hours=3))).isoformat()
    assert knowledge.search("связей", as_of=local_date) == old
    new = knowledge.search("связей")
    assert any("Первая версия" in doc["text"] for doc in old)
    assert not any("Вторая версия" in doc["text"] for doc in old)
    assert any("Вторая версия" in doc["text"] for doc in new)


def test_json_failure_retries_same_schema_with_local_validation(cloud):
    from portfolio.provider import Summary

    cloud.replies.extend(["not json", {"summary": "Контекст"}])
    assert cloud.provider._call({}, Summary, "summary").summary == "Контекст"
    assert len(cloud.requests) == 2
    assert response_schema(cloud.requests[0]) == response_schema(cloud.requests[1])
    assert all("functions" not in r and "tools" not in r for r in cloud.requests)


def test_salary_extrema_are_not_registered_risk_metrics(app):
    with TestClient(create_app(app)) as client:
        metrics = client.get("/api/catalog").json()["metrics"]
        assert "min_monthly_salary" not in metrics
        assert "max_monthly_salary" not in metrics


def test_sgr_compiles_declared_metric_selection_without_regenerating_it(cloud):
    result = metric_proposal(
        cloud,
        "Покажи долю DPD30+ по сумме",
        Plan(metrics=["issued_amount"]),
        ["dpd30_balance_rate"],
    )
    assert result.actions[-1].ids == ["dpd30_balance_rate"]
    assert len(cloud.requests) == 4
    assert not cloud.replies


def test_sgr_resolves_semantic_metric_independently_of_its_identifier(cloud):
    from portfolio.config import Catalog

    catalog = Catalog().public()
    catalog["metrics"]["renamed_risk"] = catalog["metrics"].pop("dpd30_balance_rate")
    result = metric_proposal(
        cloud,
        "Покажи DPD30 по сумме",
        Plan(view="calendar", metrics=["active_loan_count"]),
        ["renamed_risk"],
        catalog=catalog,
    )
    assert result.actions[-1].ids == ["renamed_risk"]


def test_sgr_rejects_an_unrequested_mob_before_compiling_metrics(cloud):
    from portfolio.provider import PlanEdit

    payload = request_payload("Добавь FPD и NPL90+ на MOB4", Plan(metrics=["npl30_4mob"]))
    catalog = payload["catalog"]["metrics"]
    with pytest.raises(ValueError):
        cloud.provider._compile_edit(
            payload,
            PlanEdit(
                operation_summary="",
                metric_operation="add",
                metric_names=[catalog["npl90_12mob"]["selection_label"]],
            ),
        )
    actions = cloud.provider._compile_edit(
        payload,
        PlanEdit(
            operation_summary="",
            metric_operation="add",
            metric_names=[catalog["npl90_4mob"]["selection_label"]],
        ),
    )
    assert actions[-1].ids == ["npl90_4mob"]


def test_alias_does_not_expand_to_unrequested_metric_variants(monkeypatch):
    import pytest

    from portfolio.config import Catalog
    from portfolio.provider import PlanEdit

    for key in (
        "GIGACHAT_AUTHKEY",
        "GIGACHAT_CREDENTIALS",
        "GIGACHAT_ACCESS_TOKEN",
        "GIGACHAT_CLOUD_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    catalog = Catalog().public()
    provider = GigaProvider(lambda event: None)
    edit = PlanEdit(
        operation_summary="Добавить FPD",
        metric_operation="add",
        metric_names=[
            catalog["metrics"][mid]["selection_label"] for mid in ("npl90_4mob", "npl90_4mob_count")
        ],
    )
    with pytest.raises(ValueError):
        provider._compile_edit(
            {
                "message": "Добавь FPD и NPL90+ на MOB4",
                "catalog": catalog,
                "accepted_plan": {"view": "vintage", "metrics": ["npl30_4mob"], "groups": []},
            },
            edit,
        )


def test_metric_qualifier_is_bound_to_its_own_alias(monkeypatch):
    import pytest

    from portfolio.config import Catalog
    from portfolio.provider import PlanEdit

    for key in (
        "GIGACHAT_AUTHKEY",
        "GIGACHAT_CREDENTIALS",
        "GIGACHAT_ACCESS_TOKEN",
        "GIGACHAT_CLOUD_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    catalog = Catalog().public()
    provider = GigaProvider(lambda event: None)
    edit = PlanEdit(
        operation_summary="Добавить показатели",
        metric_operation="add",
        metric_names=[
            catalog["metrics"][mid]["selection_label"]
            for mid in ("dpd30_principal_balance", "dpd90_balance_rate", "dpd90_principal_balance")
        ],
    )
    with pytest.raises(ValueError):
        provider._compile_edit(
            {
                "message": "Добавь плохой остаток DPD30+ и DPD90+ по сумме",
                "catalog": catalog,
                "accepted_plan": {
                    "view": "calendar",
                    "metrics": ["dpd30_balance_rate"],
                    "groups": [],
                },
            },
            edit,
        )


def test_json_nullable_and_returned_fields_are_validated(cloud):
    from portfolio.provider import ProviderError, Summary

    cloud.replies.append(Plan(metrics=["issued_amount"]).model_dump())
    value = cloud.provider._call_once({}, Plan, "plan")
    assert value.period_from is None
    schema = response_schema(cloud.requests[-1])
    assert {"type": "null"} in schema["properties"]["period_from"]["anyOf"]
    cloud.replies.extend([{"summary": "Контекст", "sql": "SELECT 1"}] * 2)
    with pytest.raises(ProviderError):
        cloud.provider._call({}, Summary, "summary")
    assert any(e["kind"] == "llm_error" for e in cloud.events)


def test_sgr_rejects_changes_outside_declared_slots(monkeypatch):
    import pytest

    from portfolio.config import Catalog
    from portfolio.provider import PlanEdit

    provider = GigaProvider(lambda event: None)
    payload = {
        "message": "Добавь разрез по региону",
        "accepted_plan": Plan(view="calendar", metrics=["dpd30_balance_rate"]).model_dump(),
        "catalog": Catalog().public(),
        "intent": {"changes": {"groups": True}},
    }
    edit = PlanEdit(
        operation_summary="Добавить регион",
        groups=[{"field": "region"}],
        options={"type": "options", "top_n": 100},
    )
    with pytest.raises(ValueError, match="слот"):
        provider._compile_edit(payload, edit)


def test_numeric_group_schema_uses_numbers_and_nulls(cloud):
    from portfolio.provider import PlanEdit

    payload = request_payload("Возраст меньше 20 и от 20 включительно")
    payload.update(_slot="groups", _context={}, _group_operations={"borrower_age": "bands"})
    cloud.replies.append(
        {
            "groups": {
                "borrower_age": {
                    "kind": "bands",
                    "bands": [{"label": "<20", "upper": 20}, {"label": "20+", "lower": 20}],
                }
            }
        }
    )
    result = cloud.provider._call_once(payload, PlanEdit, "slot_groups")
    bound = response_schema(cloud.requests[-1])["properties"]["groups"]["properties"][
        "borrower_age"
    ]["properties"]["bands"]["items"]["properties"]["lower"]
    assert {v["type"] for v in bound["anyOf"]} == {"number", "null"}
    assert result.groups[0].bands[0].lower is None


def test_validation_retry_does_not_double_count_actual_model_usage(cloud):
    from portfolio.provider import Summary

    cloud.replies.extend([{"summary": "Контекст", "extra": True}, {"summary": "Контекст"}])
    assert cloud.provider._call({}, Summary, "summary").summary == "Контекст"
    assert len(cloud.requests) == 2
    assert sum((e.get("usage") or {}).get("total_tokens", 0) for e in cloud.events) == 240
    assert [e for e in cloud.events if e["kind"] == "llm_error"][0]["usage"] is None


def test_filter_schema_uses_each_registered_field_type(cloud, app):
    from portfolio.provider import PlanEdit

    payload = request_payload(
        "Отбери POS со скором выше 500 и выдачами от 2025", catalog=app.repo.catalog.public()
    )
    payload.update(
        _slot="filters", _context={}, field_values={"product": {"values": ["POS"], "total": 1}}
    )
    cloud.replies.append(
        {
            "filters": {
                "score": {"mode": "set", "conditions": [{"op": "gt", "value": 500}]},
                "product": {"mode": "set", "conditions": [{"op": "eq", "value": "POS"}]},
                "origination_date": {
                    "mode": "set",
                    "conditions": [{"op": "gte", "value": "2025-01-01"}],
                },
            }
        }
    )
    value = cloud.provider._call_once(payload, PlanEdit, "slot_filters")
    assert {f.field for f in value.filters} == {"score", "product", "origination_date"}
    specs = response_schema(cloud.requests[-1])["properties"]["filters"]["properties"]

    def scalar(field):
        return specs[field]["properties"]["conditions"]["items"]["properties"]["value"]["anyOf"][0]

    assert scalar("score")["type"] == "number"
    assert scalar("origination_date")["type"] == "string"
    assert scalar("product")["enum"] == ["POS"]


def test_group_definition_cannot_silently_ignore_bands_or_width():
    import pytest
    from pydantic import ValidationError

    from portfolio.contracts import Group

    with pytest.raises(ValidationError):
        Group(field="score", kind="bucket", width=10, bands=[{"label": "low", "upper": 20}])
    with pytest.raises(ValidationError):
        Group(field="score", kind="bands", width=10, bands=[{"label": "low", "upper": 20}])


def test_sgr_corrects_invalid_group_intent_before_filling_boundaries(cloud):
    cloud.replies.extend(
        [
            {"operation": "analysis"},
            slot_decisions("groups"),
            {"operation": "bucket"},
            {"operation": "category"},
            {"groups": {"region": {"kind": "category"}}},
        ]
    )
    result = cloud.provider.propose(request_payload("Разбей по регионам"))
    assert result.actions[-1].groups[0].field == "region"
    stages = [r["messages"][0]["content"].splitlines()[0] for r in cloud.requests]
    assert stages[-3:] == [
        "Шаг: group_action_region",
        "Шаг: group_action_region",
        "Шаг: slot_groups",
    ]
    assert any(e["kind"] == "llm_error" for e in cloud.events)


def test_sgr_compiles_all_group_removals_from_typed_intent():
    from portfolio.config import Catalog
    from portfolio.provider import PlanEdit

    provider = GigaProvider(lambda event: None)
    payload = {
        "message": "Удалить разрезы",
        "accepted_plan": Plan(
            metrics=["issued_amount"],
            groups=[{"field": "region"}, {"field": "score", "kind": "bucket", "width": 100}],
        ).model_dump(),
        "catalog": Catalog().public(),
        "intent": {
            "changes": {
                "groups": True,
                "group_operations": {"region": "remove", "score": "remove"},
            }
        },
    }
    actions = provider._compile_edit(
        payload,
        PlanEdit(
            operation_summary="Удаление",
        ),
    )
    assert actions[0].mode == "remove"
    assert set(actions[0].fields) == {"region", "score"}


def test_typed_intent_distinguishes_metric_edit_from_previous_anomaly(cloud):
    request = metric_proposal(
        cloud,
        "Добавь остаток портфеля",
        Plan(view="calendar", metrics=["dpd30_balance_rate"]),
        ["portfolio_principal_balance"],
        mode="add",
    )
    assert request.kind == "analysis"
    assert request.actions[-1].ids == ["portfolio_principal_balance"]
    assert all(
        "parameters_anomaly" not in r["messages"][0]["content"].splitlines()[0]
        for r in cloud.requests
    )


def test_routing_uses_one_closed_operation_slot(cloud):
    from portfolio.provider import ROUTING_POLICY, Operation, ProviderError

    variants = {"analysis", "sql", "knowledge", "anomaly", "comparison", "monitor", "clarify"}
    for operation in sorted(variants):
        cloud.replies.append({"operation": operation})
        assert (
            cloud.provider._call_once(
                {"message": "Запрос"}, Operation, "route", policy=ROUTING_POLICY, max_tokens=64
            ).operation
            == operation
        )
        schema = response_schema(cloud.requests[-1])
        assert set(schema["properties"]) == {"operation"}
        assert set(schema["properties"]["operation"]["enum"]) == variants
        assert "tools" not in cloud.requests[-1] and "functions" not in cloud.requests[-1]
    cloud.replies.append({"operation": "unknown"})
    with pytest.raises(ProviderError):
        cloud.provider._call_once({}, Operation, "route")


def test_comparison_metric_selection_preserves_multiple_choices(cloud):
    from portfolio.contracts import ComparisonRequest

    metrics = ["dpd30_balance_rate", "dpd90_balance_rate"]
    payload = request_payload("Сравни обе доли", Plan(view="calendar", metrics=metrics))
    payload.update(_request_kind="comparison", _context={})
    cloud.replies.append({"metrics": metrics, "months_back": 3, "relative": False})
    value = cloud.provider._call_once(payload, ComparisonRequest, "parameters_comparison")
    assert value.metrics == metrics and value.kind == "comparison"
    spec = response_schema(cloud.requests[-1])["properties"]["metrics"]
    assert set(metrics) <= set(spec["items"]["enum"])


def test_ambiguous_band_intent_asks_before_generating_boundaries(cloud):
    cloud.replies.extend(
        [
            {"operation": "analysis"},
            slot_decisions("groups"),
            {"operation": "bands", "band_boundaries": "ambiguous"},
        ]
    )
    result = cloud.provider.propose(request_payload("Разбей возраст на смежные интервалы"))
    assert result.kind == "reply" and "границ" in result.message
    assert len(cloud.requests) == 3


def test_qualified_metric_variant_cannot_be_omitted(monkeypatch):
    import pytest

    from portfolio.config import Catalog
    from portfolio.provider import PlanEdit

    catalog = Catalog().public()
    provider = GigaProvider(lambda event: None)
    edit = PlanEdit(
        operation_summary="Показать показатели",
        metric_operation="replace",
        metric_names=[
            catalog["metrics"][mid]["selection_label"]
            for mid in ["portfolio_principal_balance", "dpd30_balance_rate"]
        ],
    )
    with pytest.raises(ValueError, match="Не выбраны"):
        provider._compile_edit(
            {
                "message": "Покажи остаток, DPD30+ по сумме и плохого остатка",
                "accepted_plan": Plan(metrics=["issued_amount"]).model_dump(),
                "catalog": catalog,
            },
            edit,
        )


def test_removing_bands_does_not_require_new_boundaries(cloud, app):
    from portfolio.contracts import Band, Group

    before = Plan(
        metrics=["issued_amount"],
        groups=[
            Group(field="region"),
            Group(
                field="borrower_age",
                kind="bands",
                bands=[Band(label="low", upper=20), Band(label="high", lower=20)],
            ),
        ],
    )
    cloud.replies.extend(
        [{"operation": "analysis"}, slot_decisions("groups"), {"operation": "remove"}]
    )
    request = cloud.provider.propose(request_payload("Удали возраст", before))
    assert request.actions[0].fields == ["borrower_age"]
    after = app.apply(before, request.actions)
    assert after.groups == [before.groups[0]]
    assert len(cloud.requests) == 3


def test_unparameterized_base_metrics_are_not_treated_as_variants():
    from portfolio.config import Catalog
    from portfolio.provider import PlanEdit

    catalog = Catalog().public()
    provider = GigaProvider(lambda event: None)
    edit = PlanEdit(
        operation_summary="Базовые метрики",
        metric_operation="replace",
        metric_names=[
            catalog["metrics"][mid]["selection_label"]
            for mid in ["portfolio_principal_balance", "active_loan_count"]
        ],
    )
    result = provider._compile_edit(
        {
            "message": "Покажи остаток и число активных кредитов",
            "accepted_plan": Plan(metrics=["issued_amount"]).model_dump(),
            "catalog": catalog,
        },
        edit,
    )
    assert set(result[-1].ids) == {"portfolio_principal_balance", "active_loan_count"}


def test_total_balance_is_not_qualified_by_bad_balance_phrase():
    import pytest

    from portfolio.config import Catalog
    from portfolio.provider import PlanEdit

    catalog = Catalog().public()
    catalog["metrics"]["portfolio_principal_balance"].update(
        selection_requires_qualifier=True, selection_qualifiers=["остаток"]
    )
    provider = GigaProvider(lambda event: None)
    edit = PlanEdit(
        operation_summary="Динамика просрочки",
        metric_operation="replace",
        metric_names=[
            catalog["metrics"][mid]["selection_label"]
            for mid in [
                "dpd30_balance_rate",
                "dpd30_principal_balance",
                "portfolio_principal_balance",
            ]
        ],
    )
    with pytest.raises(ValueError):
        provider._compile_edit(
            {
                "message": "Покажи DPD30+ по сумме и плохой остаток",
                "accepted_plan": Plan(view="calendar", metrics=["dpd30_balance_rate"]).model_dump(),
                "catalog": catalog,
            },
            edit,
        )


def test_coordinated_absolute_metrics_keep_the_same_variant():
    from portfolio.config import Catalog
    from portfolio.provider import PlanEdit

    catalog = Catalog().public()
    provider = GigaProvider(lambda event: None)
    names = ["portfolio_principal_balance", "dpd30_principal_balance", "dpd90_principal_balance"]
    edit = PlanEdit(
        operation_summary="Две суммы",
        metric_operation="replace",
        metric_names=[catalog["metrics"][mid]["selection_label"] for mid in names],
    )
    actions = provider._compile_edit(
        {
            "message": "Оставь остаток и обе суммы DPD30+ и DPD90+",
            "accepted_plan": Plan(view="calendar", metrics=names).model_dump(),
            "catalog": catalog,
        },
        edit,
    )
    assert set(actions[0].ids) == set(names)


def test_planning_cards_are_bounded_versioned_and_selected_without_indexing(app, monkeypatch):
    def forbidden():
        raise AssertionError("Индексация внутри диалога")

    monkeypatch.setattr(app.knowledge, "refresh", forbidden)
    cards = app.knowledge.planning_context("Покажи динамику остатка помесячно")
    assert cards and len(cards) <= 3
    assert sum(len(card["text"]) for card in cards) <= 1800
    assert any("calendar" in card["text"] for card in cards)
    assert all(card["revision"] and card["source"] and card["hash"] for card in cards)
    sid = app.new_session()["id"]
    app.active_session = sid
    payload = app._payload(sid, "Покажи динамику помесячно")
    app.active_session = None
    assert payload["planning_knowledge"]
    assert any(event["kind"] == "planning_knowledge" for event in app.inspect(sid)["traces"])


def test_cloudru_openai_compatible_chat_and_embeddings(monkeypatch):
    import sys
    from types import ModuleType

    from portfolio.provider import GigaProvider, Operation

    monkeypatch.setenv("GIGACHAT_CLOUD_KEY", "test-key")
    monkeypatch.delenv("GIGACHAT_AUTHKEY", raising=False)
    monkeypatch.setenv("EMBEDDING_BACKEND", "cloudru")
    calls = {}

    class CloudClient:
        def __init__(self, **kwargs):
            calls["client"] = kwargs
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.complete))
            self.embeddings = SimpleNamespace(create=self.embed)

        def complete(self, **kwargs):
            calls["chat"] = kwargs
            message = SimpleNamespace(
                content=json.dumps(
                    {
                        "operation": "clarify",
                    }
                )
            )
            return SimpleNamespace(
                model=kwargs["model"],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=2, total_tokens=12),
                choices=[SimpleNamespace(finish_reason="stop", message=message)],
            )

        def embed(self, **kwargs):
            calls["embedding"] = kwargs
            return SimpleNamespace(
                data=[
                    SimpleNamespace(index=i, embedding=[0.1, 0.2])
                    for i, _ in enumerate(kwargs["input"])
                ],
                model=kwargs["model"],
                usage=None,
            )

    fake_openai = ModuleType("openai")
    fake_openai.OpenAI = CloudClient
    monkeypatch.setitem(sys.modules, "openai", fake_openai)
    events = []
    provider = GigaProvider(events.append)

    assert provider.available
    assert calls["client"] == {
        "api_key": "test-key",
        "base_url": "https://foundation-models.api.cloud.ru/v1",
        "timeout": 60,
        "max_retries": 0,
    }
    result = provider._call_once({"message": "ответь"}, Operation, "route", max_tokens=64)
    assert result.operation == "clarify"
    assert calls["chat"]["model"] == "GigaChat/GigaChat-2-Max"
    assert "tools" not in calls["chat"]
    assert "response_format" not in calls["chat"]
    assert "Схема ответа:" in calls["chat"]["messages"][0]["content"]
    vectors = provider.embed(["первый документ", "второй документ"])
    assert vectors == [[0.1, 0.2], [0.1, 0.2]]
    assert calls["embedding"]["model"] == "ai-sage/Giga-Embeddings-instruct-3B"
    assert events[-1]["backend"] == "cloudru"


def test_segments_compile_preserves_metrics_and_uses_shared_core(app):
    from portfolio.contracts import OptionsAction, WindowAction
    from portfolio.provider import PlanEdit

    before = Plan(view="vintage", metrics=["npl30_4mob"])
    edit = PlanEdit(
        operation_summary="Общий рейтинг возрастов",
        view="segments",
        groups=[{"field": "borrower_age", "kind": "bucket", "width": 10}],
        window=WindowAction(type="window", last_months=6),
        options=OptionsAction(type="options", rank_metric="npl30_4mob"),
    )
    provider = GigaProvider(lambda _: None)
    actions = provider._compile_edit(
        {
            "message": "Рейтинг возрастов за шесть винтажей",
            "accepted_plan": before.model_dump(),
            "catalog": app.repo.catalog.public(),
        },
        edit,
    )
    plan = app.apply(before, actions)
    assert plan.view == "segments" and plan.metrics == before.metrics
    assert plan.top_n is None and plan.rank_metric == "npl30_4mob"
    result = app.engine.run(plan)
    assert result["rows"] and all(r["period"][:7] == result["coverage"][:7] for r in result["rows"])


def test_cloud_operation_uses_one_closed_slot_without_tools(monkeypatch):
    import httpx
    from openai import OpenAI

    from portfolio.provider import ROUTING_POLICY, Operation

    monkeypatch.setenv("GIGACHAT_CLOUD_KEY", "test")
    seen = []

    def respond(request):
        body = json.loads(request.content)
        seen.append(body)
        if len(seen) == 1:
            return httpx.Response(503, json={"error": {"message": "temporarily unavailable"}})
        return httpx.Response(
            200,
            json={
                "id": "test",
                "object": "chat.completion",
                "created": 0,
                "model": "GigaChat/GigaChat-2-Max",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": '{"operation":"analysis"}'},
                    }
                ],
                "usage": {"prompt_tokens": 80, "completion_tokens": 5, "total_tokens": 85},
            },
        )

    events = []
    provider = GigaProvider(events.append)
    provider.client = OpenAI(
        api_key="test",
        base_url="https://example.test/v1",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(respond)),
    )
    result = provider._call(
        {"message": "Покажи динамику"}, Operation, "route", policy=ROUTING_POLICY, max_tokens=64
    )
    assert result.operation == "analysis"
    body = seen[0]
    assert "tools" not in body and "tool_choice" not in body
    schema = json.loads(body["messages"][0]["content"].split("\nСхема ответа: ", 1)[1])
    assert list(schema["properties"]) == ["operation"]
    assert len(schema["properties"]["operation"]["enum"]) == 7
    assert len(body["messages"][0]["content"]) < 1000
    assert events[0]["kind"] == "llm_raw"
    success = next(event for event in events if event["kind"] == "llm")
    assert len(seen) == 2 and any(e["kind"] == "llm_retry" for e in events)
    assert success["request"] == body
    assert success["usage"]["total_tokens"] == 85
    assert sum((e.get("usage") or {}).get("total_tokens", 0) for e in events) == 85
    provider.client.close()


def test_cloud_sgr_fills_only_selected_slots_and_preserves_other_groups(app, monkeypatch):
    from portfolio.contracts import Band, Group, OptionsAction, WindowAction
    from portfolio.provider import (
        FieldOperation,
        Operation,
        PlanEdit,
        SlotDecision,
        SlotSelection,
    )

    plan = Plan(
        metrics=["npl30_4mob"],
        groups=[Group(field="region"), Group(field="score", kind="bucket", width=100)],
    )
    provider = GigaProvider(lambda _: None)
    replies = [
        ("route", Operation(operation="analysis")),
        (
            "select_slots",
            SlotSelection(
                **slot_decisions("view", "metrics", "filters", "groups", "window", "ranking")
            ),
        ),
        ("slot_view", PlanEdit(operation_summary="", view="segments")),
        (
            "slot_groups",
            PlanEdit(
                operation_summary="", groups=[Group(field="borrower_age", kind="bucket", width=10)]
            ),
        ),
        (
            "slot_window",
            PlanEdit(operation_summary="", window=WindowAction(type="window", last_months=6)),
        ),
        (
            "slot_ranking",
            PlanEdit(
                operation_summary="",
                options=OptionsAction(type="options", rank_metric="npl30_4mob"),
            ),
        ),
        ("route", Operation(operation="analysis")),
        ("select_slots", SlotSelection(**slot_decisions("groups"))),
        (
            "slot_groups",
            PlanEdit(
                operation_summary="",
                groups=[
                    Group(
                        field="borrower_age",
                        kind="bands",
                        bands=[Band(label="<20", upper=20), Band(label="20+", lower=20)],
                    )
                ],
            ),
        ),
    ]

    def scripted(payload, cls, stage, **kwargs):
        if stage.startswith("group_action_"):
            field = payload["_field"]
            banded = "меньше 20" in payload["message"]
            op = (
                ("bands" if banded else "bucket")
                if field == "borrower_age"
                else "remove"
                if field == "region" and not banded
                else "keep"
            )
            return FieldOperation(
                operation=op, band_boundaries="explicit" if op == "bands" else "not_applicable"
            )
        if stage == "slot_metric_operation":
            return PlanEdit(operation_summary="", metric_operation="keep")
        if stage.startswith("decide_"):
            return SlotDecision(action="keep" if stage == "decide_filters" else "change")
        expected, value = replies.pop(0)
        assert stage == expected
        assert isinstance(value, cls)
        context = payload.get("_context", {})
        assert "current_result" not in context and "sql_schema" not in context
        if stage == "route":
            assert not payload.get("planning_knowledge")
        return value

    monkeypatch.setattr(provider, "_call", scripted)
    catalog = app.repo.catalog.public()

    def ask(message, before):
        return provider.propose(
            {
                "message": message,
                "accepted_plan": before.model_dump(),
                "catalog": catalog,
                "history": [],
                "planning_knowledge": [],
            }
        )

    request = ask("Худшие сегменты по возрасту вместо региона за последние 6 винтажей", plan)
    current = app.apply(plan, request.actions)
    assert current.view == "segments" and current.metrics == plan.metrics
    assert current.top_n is None and current.rank_metric == "npl30_4mob"
    assert [g.field for g in current.groups] == ["score", "borrower_age"]
    assert current.period_from and current.period_to
    next_request = ask("Возраст теперь меньше 20 и от 20 включительно", current)
    changed = app.apply(current, next_request.actions)
    assert changed.groups[0] == current.groups[0]
    assert changed.groups[1].kind == "bands"
    assert changed.model_dump(exclude={"groups"}) == current.model_dump(exclude={"groups"})
    assert not replies


def test_cloud_slot_wire_handles_unbounded_groups_and_options(app, monkeypatch):
    import httpx
    from openai import OpenAI

    from portfolio.contracts import MonitorRequest
    from portfolio.provider import Changes, FieldOperation, PlanEdit

    monkeypatch.setenv("GIGACHAT_CLOUD_KEY", "test")
    replies = {
        "slot_group_operations": {
            "group_operations": {"Возраст": "bands"},
            "band_boundaries": "explicit",
        },
        "slot_groups": {
            "groups": {
                "borrower_age": {
                    "kind": "bands",
                    "bands": [
                        {"label": "<20", "lower": None, "upper": 20},
                        {"label": "20+", "lower": 20, "upper": None},
                    ],
                }
            }
        },
        "slot_ranking": {
            "options": {"rank_metric": app.repo.catalog.metrics["npl30_4mob"]["selection_label"]}
        },
    }
    seen = []

    def respond(request):
        body = json.loads(request.content)
        seen.append(body)
        name = body["messages"][0]["content"].splitlines()[0].removeprefix("Шаг: ")
        return httpx.Response(
            200,
            json={
                "id": "test",
                "object": "chat.completion",
                "created": 0,
                "model": "GigaChat/GigaChat-2-Max",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": json.dumps(replies[name])},
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            },
        )

    provider = GigaProvider(lambda _: None)
    provider.client = OpenAI(
        api_key="test",
        base_url="https://example.test/v1",
        http_client=httpx.Client(transport=httpx.MockTransport(respond)),
    )
    payload = {
        "message": "Измени только возрастные группы",
        "catalog": app.repo.catalog.public(),
        "accepted_plan": Plan(metrics=["npl30_4mob"]).model_dump(),
        "fields": {"borrower_age": {"title": "Возраст", "type": "INTEGER"}},
        "_context": {},
        "_group_operations": {"borrower_age": "bands"},
    }
    operations = provider._call_once(
        payload | {"_slot": "group_operations"},
        Changes,
        "slot_group_operations",
        policy="Выбери поля.",
    )
    assert operations.group_operations == {"borrower_age": "bands"}
    groups = provider._call_once(
        payload | {"_slot": "groups"}, PlanEdit, "slot_groups", policy="Заполни интервалы."
    )
    assert groups.groups[0].bands[0].lower is None
    assert groups.groups[0].bands[1].upper is None
    ranked = provider._call_once(
        payload | {"_slot": "ranking"}, PlanEdit, "slot_ranking", policy="Выбери метрику."
    )
    assert ranked.options.rank_metric == "npl30_4mob"
    for body in seen:
        schema = json.loads(body["messages"][0]["content"].split("\nСхема ответа: ", 1)[1])
        assert "metric_names" not in schema["properties"]
        assert "catalog" not in body["messages"][1]["content"]
        assert "tools" not in body
    import pytest

    from portfolio.provider import ProviderError

    replies["slot_groups"] = {"groups": {"region": {"kind": "category"}}}
    with pytest.raises(ProviderError) as wrong_field:
        provider._call_once(
            payload | {"_slot": "groups"},
            PlanEdit,
            "slot_groups",
            policy="Меняется только возраст.",
        )
    assert any(e["type"] == "extra_forbidden" for e in wrong_field.value.__cause__.errors())
    replies["slot_ranking"]["filters"] = []
    with pytest.raises(ProviderError) as failure:
        provider._call_once(
            payload | {"_slot": "ranking"}, PlanEdit, "slot_ranking", policy="Выбери метрику."
        )
    assert failure.value.__cause__.errors()[0]["type"] == "extra_forbidden"
    replies["group_action_borrower_age"] = {"operation": "remove"}
    with pytest.raises(ProviderError):
        provider._call_once(
            payload | {"_field": "borrower_age"},
            FieldOperation,
            "group_action_borrower_age",
            policy="Выбери действие.",
        )
    replies["parameters_monitor"] = {"action": "save", "name": "Проверка"}
    monitor = provider._call_once(
        payload | {"_request_kind": "monitor", "_monitor_action": "save"},
        MonitorRequest,
        "parameters_monitor",
        policy="Сохрани текущий анализ.",
    )
    assert monitor.metrics is None
    schema = json.loads(seen[-1]["messages"][0]["content"].split("\nСхема ответа: ", 1)[1])
    assert "metrics" not in schema["properties"]
    assert schema["properties"]["action"]["enum"] == ["save"]
    provider.client.close()


def test_field_scope_is_derived_from_catalog_and_does_not_confuse_mob():
    from portfolio.provider import field_mentions

    fields = {
        "renamed_region": {"title": "Регион", "aliases": ["район"]},
        "renamed_age": {"title": "Возраст"},
        "renamed_score": {"title": "Скорбалл", "aliases": ["скор"]},
    }
    assert set(field_mentions(fields, "Убери возраст, по районам оставь")) == {
        "renamed_age",
        "renamed_region",
    }
    assert field_mentions(fields, "Добавь разрез по скору") == ["renamed_score"]
    assert field_mentions(fields, "Покажи NPL30 на MOB4 помесячно") == []


def test_only_cloud_key_enables_model_transport(monkeypatch):
    monkeypatch.delenv("GIGACHAT_CLOUD_KEY", raising=False)
    monkeypatch.setenv("GIGACHAT_AUTHKEY", "unused")
    monkeypatch.setenv("GIGACHAT_ACCESS_TOKEN", "unused")
    monkeypatch.setenv("EMBEDDING_BACKEND", "local")
    provider = GigaProvider(lambda _: None)
    assert not provider.available


def test_dynamic_metric_enum_is_validated_before_compilation(cloud):
    from portfolio.provider import PlanEdit

    payload = request_payload(
        "Покажи DPD30+ по сумме", Plan(view="calendar", metrics=["active_loan_count"])
    )
    payload.update(_slot="metrics", _context={}, _metric_operation="replace")
    label = payload["catalog"]["metrics"]["dpd30_balance_rate"]["selection_label"]
    cloud.replies.extend(
        [
            {"metric_operation": "replace", "metric_names": ["несуществующая метрика"]},
            {"metric_operation": "replace", "metric_names": [label]},
        ]
    )
    result = cloud.provider._call(payload, PlanEdit, "slot_metrics")
    assert result.metric_names == [label]
    assert len(cloud.requests) == 2
    assert response_schema(cloud.requests[0]) == response_schema(cloud.requests[1])
    assert len([e for e in cloud.events if e["kind"] == "llm_error"]) == 1


def test_repeated_metric_removal_after_view_change(cloud):
    for view, metrics in [
        ("calendar", ["dpd30_balance_rate", "dpd60_balance_rate"]),
        ("segments", ["dpd30_balance_rate"]),
    ]:
        request = metric_proposal(
            cloud,
            "Убери DPD60+",
            Plan(view=view, metrics=metrics),
            ["dpd60_balance_rate"],
            mode="remove",
        )
        if "dpd60_balance_rate" in metrics:
            assert request.actions[-1].ids == ["dpd60_balance_rate"]
        else:
            assert request.actions == []


def test_multiple_category_groups_share_parameter_contract(cloud):
    cloud.replies.extend(
        [
            {"operation": "analysis"},
            slot_decisions("groups"),
            {"operation": "category"},
            {"operation": "category"},
            {"groups": {"region": {"kind": "category"}, "product": {"kind": "category"}}},
        ]
    )
    result = cloud.provider.propose(request_payload("Разбей по региону и продукту"))
    assert {g.field for g in result.actions[-1].groups} == {"region", "product"}
    assert len(cloud.requests) == 5


def test_every_slot_requires_an_explicit_decision(cloud):
    from portfolio.provider import ProviderError, SlotSelection

    cloud.replies.append({"view": "change"})
    with pytest.raises(ProviderError):
        cloud.provider._call_once(
            request_payload("Покажи календарную динамику"), SlotSelection, "select_slots"
        )
    assert cloud.events[-1]["kind"] == "llm_error"
    schema = response_schema(cloud.requests[-1])
    assert set(schema["required"]) == set(slot_decisions())


def test_route_receives_bounded_catalog_and_retrieved_context(cloud):
    payload = request_payload("Оставь продукт POS")
    payload["field_values"] = {"product": {"values": ["POS", "Авто"], "total": 2}}
    payload["planning_knowledge"] = [
        {
            "id": "test-card",
            "source": "test-fixture",
            "text": "Фильтр отбирает кредиты по значениям поля.",
        }
    ]
    cloud.replies.extend([{"operation": "analysis"}, slot_decisions()])
    cloud.provider.propose(payload)
    content = cloud.requests[0]["messages"][1]["content"]
    context = json.loads(content.split("\nИсходная реплика", 1)[0])
    assert context["matched_fields"]["product"]["values"] == ["POS"]
    assert context["matched_fields"]["product"]["title"] == "Продукт"
    assert context["knowledge"][0]["source"] == "test-fixture"
    assert "Авто" not in content


def test_partner_approval_and_new_repeat_followup_apply_named_changes(app, cloud, monkeypatch):
    """Replay the slot decisions that previously discarded the channel and the follow-up."""
    monkeypatch.setattr(app, "provider", cloud.provider)
    seen = []

    def propose_slot(payload, schema, stage, **kwargs):
        seen.append(stage)
        first_turn = "approval rate" in payload["message"]
        responses = {
            "route": {"operation": "analysis"},
            "select_slots": slot_decisions(
                *("metrics", "filters", "groups", "window") if first_turn else ("metrics", "groups")
            ),
            "slot_metric_operation": {"metric_operation": "replace" if first_turn else "keep"},
            "slot_metrics": {
                "metric_operation": "replace", "metric_names": ["Доля одобренных заявок"]
            },
            "decide_filters": {"action": "keep"},
            "slot_window": {
                "window": {"type": "window", "period_from": "2026-04-01", "period_to": "2026-06-30"}
            },
        }
        response = responses.get(stage, {"operation": "keep"})
        if "operation_summary" in schema.model_fields:
            response = {"operation_summary": "", **response}
        return schema.model_validate(response)

    monkeypatch.setattr(cloud.provider, "_call", propose_slot)
    with TestClient(create_app(app)) as client:
        session = client.post("/api/sessions").json()
        sid = session["id"]
        starting = session["plan"] | {"groups": [{"field": "region"}]}
        client.post("/api/analyze", json={"session_id": sid, "plan": starting}).raise_for_status()
        first = client.post("/api/chat", json={
            "session_id": sid, "message": "Покажи approval rate по partner за второй квартал 2026."
        }).json()
        assert first["kind"] == "analysis", first
        assert first["plan"]["filters"] == [{"field": "channel", "op": "eq", "value": "partner"}]
        assert [g["field"] for g in first["plan"]["groups"]] == ["region"]
        assert not any(stage.startswith("group_action_") for stage in seen)

        manual = first["plan"] | {"metrics": ["issued_amount", "npl30_2mob", "approval_rate"]}
        edited = client.post("/api/analyze", json={"session_id": sid, "plan": manual}).json()
        follow = client.post("/api/chat", json={
            "session_id": sid, "message": "Разбей по new/repeat и покажи количество заявок"
        }).json()
        assert follow["kind"] == "analysis", follow
        assert follow["plan"]["metrics"] == [*manual["metrics"], "application_count"]
        assert [g["field"] for g in follow["plan"]["groups"]] == ["new_repeat"]
        assert follow["plan"]["filters"] == first["plan"]["filters"]
        assert follow["plan"]["period_from"] == first["plan"]["period_from"]
        assert follow["plan"]["period_to"] == first["plan"]["period_to"]
        assert follow["analysis"]["snapshot_id"] == edited["analysis"]["snapshot_id"]


def test_monthly_approval_report_anchors_quarter_to_snapshot(app, cloud, monkeypatch):
    monkeypatch.setattr(app, "provider", cloud.provider)
    def slot(payload, schema, stage, **kwargs):
        responses = {
            "route": {"operation": "analysis"},
            "select_slots": slot_decisions("view", "metrics", "filters", "window"),
            "slot_view": {"view": "calendar"},
            "slot_metric_operation": {"metric_operation": "replace"},
            "slot_metrics": {"metric_operation": "replace",
                             "metric_names": ["Доля одобренных заявок", "Количество заявок"]},
            "decide_filters": {"action": "keep"},
            "slot_window": {"window": {"type": "window", "period_from": "2024-04-01",
                                       "period_to": "2024-06-30"}},
        }
        response = responses[stage]
        if "operation_summary" in schema.model_fields:
            response = {"operation_summary": "", **response}
        return schema.model_validate(response)

    monkeypatch.setattr(cloud.provider, "_call", slot)
    with TestClient(create_app(app)) as client:
        sid = client.post("/api/sessions").json()["id"]
        response = client.post("/api/chat", json={"session_id": sid, "message":
            "Покажи долю одобрений и число заявок за II квартал, только партнёрский канал, по месяцам"})
        response.raise_for_status()
    result = response.json()
    assert result["kind"] == "analysis", result
    plan = result["plan"]
    assert plan["view"] == "vintage"
    assert plan["metrics"] == ["approval_rate", "application_count"]
    assert [plan["period_from"], plan["period_to"]] == ["2026-04-01", "2026-06-30"]
    assert plan["filters"] == [{"field": "channel", "op": "eq", "value": "partner"}]
