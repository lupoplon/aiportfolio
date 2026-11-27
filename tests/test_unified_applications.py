"""Unified application source and joint metrics through public boundaries."""

from fastapi.testclient import TestClient

from portfolio.config import Catalog
from portfolio.preparation import assemble
from portfolio.web import create_app
from test_preparation_v2 import publish_sources, rows


def unified_sources():
    return {
        "applications": (
            b"application_id,customer_id,application_date,decision,product,loan_id,origination_date,original_principal_amount,interest_rate,original_term_months\n"
            b"A1,C1,2026-01-01,2,POS,L1,2026-01-01,1000,0.2,12\n"
            b"A2,C2,2026-01-01,2,POS,L2,2026-01-01,2000,0.2,12\n"
            b"A3,C3,2026-01-01,0,POS,,,,,\n"
            b"A4,C4,2026-01-01,1,POS,,,,,\n"
        ),
        "monthly": b"loan_id,snapshot_date,principal_balance,status,days_past_due\nL1,2026-01-31,900,active,90\nL2,2026-01-31,1800,active,0\n",
        "overdue": b"customer_id,loan_id,overdue_start_date,overdue_end_date\n",
    }


def test_unified_source_keeps_all_applications_and_projects_only_issued_loans():
    result = assemble(unified_sources(), Catalog())
    assert result["report"]["counts"]["applications"] == 4
    assert result["report"]["counts"]["loans"] == 2
    assert len(rows(result["mart"])) == 4
    assert {r["decision"] for r in rows(result["mart"])} == {"0", "1", "2"}
    assert "loans.csv" not in result["tables"]


def test_application_and_issuance_metrics_can_be_selected_together(app):
    with TestClient(create_app(app)) as client:
        published = publish_sources(client, unified_sources())
        sid = client.post("/api/sessions").json()["id"]
        response = client.post("/api/analyze", json={"session_id": sid, "plan": {
            "view": "vintage", "metrics": ["application_count", "approval_rate", "issued_loan_count", "issued_amount"],
            "snapshot_id": published["snapshot_id"],
        }})
        assert response.status_code == 200, response.text
        row = response.json()["analysis"]["rows"][0]
        assert row["application_count"] == 4
        assert row["approval_rate"] == 0.75
        assert row["issued_loan_count"] == 2
        assert row["issued_amount"] == 3000
        assert row["_evidence"]["approval_rate"]["denominator"] == 4
        assert row["_evidence"]["issued_amount"]["sample"] == 2


def test_loader_exposes_one_application_source_and_generic_code_labels(app):
    with TestClient(create_app(app)) as client:
        sources = client.get("/api/preparation").json()["sources"]
        assert set(sources) == {"applications", "monthly", "overdue", "features", "bki"}
        batch = client.post("/api/preparation/batches", json={"name": "unified"}).json()
        for kind, content in unified_sources().items():
            assert client.put(f"/api/preparation/batches/{batch['id']}/sources/{kind}", content=content).status_code == 200
        columns = client.get(f"/api/preparation/batches/{batch['id']}/columns").json()["columns"]
        loan = next(c for c in columns if c["source"] == "applications" and c["field"] == "loan_id")
        assert loan["role"] == "loan_id"
        assert loan["protected"] is True
        decision = next(c for c in columns if c["field"] == "decision")
        assert decision["value_labels"]["0"] == "Отказ"
        status = next(c for c in columns if c["field"] == "status")
        assert status["value_labels"]["closed"] == "Закрыт"


def test_conflicting_application_or_credit_keys_do_not_multiply_population():
    sources = unified_sources()
    sources["applications"] += b"A1,C1,2026-01-01,2,POS,L_OTHER,2026-01-01,9999,0.2,12\n"
    result = assemble(sources, Catalog())
    assert result["report"]["counts"]["applications"] == 3
    assert result["report"]["counts"]["loans"] == 1
    assert result["report"]["quality"]["status"] == "PARTIAL"
    assert any(i["source"] == "applications" and i["reason"] == "DUPLICATE_CONFLICT" for i in result["report"]["issues"])


def test_bad_credit_part_keeps_valid_application_but_not_bad_credit_values():
    sources = unified_sources()
    sources["applications"] = sources["applications"].replace(b"L1,2026-01-01,1000", b"L1,2026-01-01,broken")
    result = assemble(sources, Catalog())
    assert result["report"]["counts"]["applications"] == 4
    assert result["report"]["counts"]["loans"] == 1
    app = next(r for r in rows(result["mart"]) if r["application_id"] == "A1")
    assert app["decision"] == "2"
    assert app["original_principal_amount"] == ""
    assert result["report"]["quality"]["unlinked_applications"] == ["A1"]


def test_early_check_uses_current_selection_without_automatic_score_segments(app, monkeypatch):
    monkeypatch.setenv("EDA_MVP_ENABLED", "1")
    response = app.analysis_tools.run({
        "plan": {"view": "vintage", "metrics": ["first_payment_delay"]},
        "operation": {"kind": "early_warning", "group_scope": "current_context", "min_n": 1},
    })
    assert response["data"]["rows"]
    assert all(row["predicate"] == [] for row in response["data"]["rows"])


def test_inline_features_and_bki_are_configured_from_one_dataset_and_used_in_analysis(app):
    from portfolio.preparation import encode_csv

    sources = unified_sources()
    records = [dict(r, utilization="0.2" if r["application_id"] == "A1" else "0.8",
                    bki__score="730" if r["application_id"] == "A1" else "650")
               for r in rows(sources["applications"])]
    sources["applications"] = encode_csv(records, list(records[0]))
    with TestClient(create_app(app)) as client:
        batch = client.post("/api/preparation/batches", json={"name": "all inline"}).json()
        for kind, content in sources.items():
            assert client.put(f"/api/preparation/batches/{batch['id']}/sources/{kind}", content=content).status_code == 200
        columns = f"/api/preparation/batches/{batch['id']}/columns"
        configured = client.put(columns, json={"columns": [
            {"source": "applications", "field": "utilization", "dtype": "REAL", "analytical_enabled": True, "unit": "ratio"},
            {"source": "applications", "field": "bki__score", "dtype": "INTEGER", "analytical_enabled": True},
        ]})
        assert configured.status_code == 200, configured.text
        built = client.post(f"/api/preparation/batches/{batch['id']}/build")
        assert built.status_code == 200, built.text
        published = client.post(f"/api/preparation/builds/{built.json()['id']}/publish")
        assert published.status_code == 200, published.text
        sid = client.post("/api/sessions").json()["id"]
        result = client.post("/api/analyze", json={"session_id": sid, "plan": {
            "view": "segments", "metrics": ["application_count", "issued_amount"],
            "groups": [{"field": "bki__score"}], "snapshot_id": published.json()["snapshot_id"],
        }})
        assert result.status_code == 200, result.text
        assert {r["bki__score"]: (r["application_count"], r["issued_amount"])
                for r in result.json()["analysis"]["rows"]} == {"730": (1, 1000), "650": (3, 2000)}


def test_conflicting_inline_and_separate_features_are_unknown_in_both_projections():
    from portfolio.preparation import encode_csv

    sources = unified_sources()
    records = [dict(r, score="600", bki__score="700") for r in rows(sources["applications"])]
    sources["applications"] = encode_csv(records, list(records[0]))
    sources["features"] = b"application_id,score\nA1,650\n"
    sources["bki"] = b"application_id,score\nA1,750\n"
    result = assemble(sources, Catalog())
    first = next(r for r in rows(result["mart"]) if r["application_id"] == "A1")
    assert first["score"] == ""
    assert first["bki__score"] == ""
    assert result["report"]["counts"]["loans"] == 2
    assert sum(i["reason"] == "VALUE_CONFLICT" for i in result["report"]["issues"]) == 2


def test_future_inline_feature_dates_mask_features_without_erasing_loan():
    from portfolio.preparation import encode_csv

    sources = unified_sources()
    records = [dict(r, score="600", bki__score="700", features_as_of="2026-01-02", bki_as_of="2026-01-02")
               for r in rows(sources["applications"])]
    sources["applications"] = encode_csv(records, list(records[0]))
    result = assemble(sources, Catalog())
    assert result["report"]["counts"]["applications"] == 4
    assert result["report"]["counts"]["loans"] == 2
    assert all(r["score"] == "" and r["bki__score"] == "" for r in rows(result["mart"]))
    assert any(i["reason"] == "FUTURE_FEATURE" for i in result["report"]["issues"])


def test_joint_metrics_keep_application_and_origination_dates_separate(app):
    from portfolio.preparation import encode_csv

    sources = unified_sources()
    applications = rows(sources["applications"])
    applications[1]["origination_date"] = "2026-02-01"
    sources["applications"] = encode_csv(applications, list(applications[0]))
    observations = rows(sources["monthly"])
    observations[1]["snapshot_date"] = "2026-02-28"
    observations.append(dict(observations[0], snapshot_date="2026-02-28"))
    sources["monthly"] = encode_csv(observations, list(observations[0]))
    with TestClient(create_app(app)) as client:
        published = publish_sources(client, sources)
        sid = client.post("/api/sessions").json()["id"]
        response = client.post("/api/analyze", json={"session_id": sid, "plan": {
            "view": "vintage", "metrics": ["application_count", "issued_amount"],
            "snapshot_id": published["snapshot_id"],
        }})
        assert response.status_code == 200, response.text
        result = {r["period"]: r for r in response.json()["analysis"]["rows"]}
        assert result["2026-01-01"]["application_count"] == 4
        assert result["2026-01-01"]["issued_amount"] == 1000
        assert result["2026-02-01"]["application_count"] is None
        assert result["2026-02-01"]["issued_amount"] == 2000


def test_joint_top_n_reaggregates_application_denominators_and_issuance(app):
    from portfolio.preparation import encode_csv

    sources = unified_sources()
    channels = {"A1": "partner", "A2": "direct", "A3": "direct", "A4": "broker"}
    records = [dict(r, channel=channels[r["application_id"]]) for r in rows(sources["applications"])]
    sources["applications"] = encode_csv(records, list(records[0]))
    with TestClient(create_app(app)) as client:
        published = publish_sources(client, sources)
        sid = client.post("/api/sessions").json()["id"]
        response = client.post("/api/analyze", json={"session_id": sid, "plan": {
            "view": "segments", "metrics": ["application_count", "approval_rate", "issued_amount"],
            "groups": [{"field": "channel"}], "top_n": 1, "rank_metric": "application_count",
            "contribution": True, "snapshot_id": published["snapshot_id"],
        }})
        assert response.status_code == 200, response.text
        result = {r["channel"]: r for r in response.json()["analysis"]["rows"]}
        assert result["direct"]["application_count"] == 2
        assert result["direct"]["approval_rate"] == 0.5
        assert result["direct"]["issued_amount"] == 2000
        assert result["Other"]["application_count"] == 2
        assert result["Other"]["approval_rate"] == 1
        assert result["Other"]["issued_amount"] == 1000


def test_new_unified_publication_preserves_old_catalog_artifact(tmp_path):
    from copy import deepcopy
    from conftest import ScriptedProvider
    from portfolio.data import Repository
    from portfolio.demo import bundles
    from portfolio.service import Application
    from portfolio.contracts import Plan

    data = deepcopy(Catalog().data)
    data["tables"]["applications"]["fields"]["decision"]["name"] = "decision".upper()
    old_catalog = Catalog(data=data)
    app = Application(Repository(tmp_path / "old.sqlite", old_catalog), ScriptedProvider())
    try:
        app.upload(bundles(old_catalog, count=32)["2026-06-01"])
        sid = app.new_session()["id"]
        before = app.analyze(sid, Plan(view="vintage", metrics=["application_count"]))["analysis"]
        with TestClient(create_app(app)) as client:
            published = publish_sources(client, unified_sources())
            assert published["counts"]["applications"] == 4
            assert client.get("/api/catalog").json()["tables"]["applications"]["fields"]["decision"]["name"] == "decision"
            assert app.archive.artifact(before["analysis_id"]) == before
    finally:
        app.checkpoint_conn.close()
        app.repo.db.close()


def test_application_sample_uses_optional_credit_fields_without_duplicate_requests(app):
    with TestClient(create_app(app)) as client:
        published = publish_sources(client, unified_sources())
        response = client.post("/api/analysis-tools/run", json={
            "plan": {"view": "segments", "metrics": ["application_count"],
                     "filters": [{"field": "original_principal_amount", "op": "gte", "value": 2000}]},
            "snapshot_id": published["snapshot_id"],
            "operation": {"kind": "sample", "source": "applications",
                          "columns": ["application_id", "loan_id", "original_principal_amount"]},
        })
        assert response.status_code == 200, response.text
        assert response.json()["data"]["rows"] == [{"application_id": "A2", "loan_id": "L2", "original_principal_amount": 2000}]


def test_replacing_split_batch_with_unified_source_does_not_reuse_hidden_loan_file(app):
    from test_preparation_v2 import source_fixture

    with TestClient(create_app(app)) as client:
        batch = client.post("/api/preparation/batches", json={"name": "convert"}).json()
        path = f"/api/preparation/batches/{batch['id']}"
        for kind, content in source_fixture().items():
            assert client.put(path + "/sources/" + kind, content=content).status_code == 200
        assert "loans" in client.get(path).json()["sources"]
        for kind, content in unified_sources().items():
            assert client.put(path + "/sources/" + kind, content=content).status_code == 200
        assert "loans" not in client.get(path).json()["sources"]
        build = client.post(path + "/build")
        assert build.status_code == 200, build.text
        assert build.json()["report"]["counts"]["applications"] == 4
        assert build.json()["report"]["counts"]["loans"] == 2


def test_controls_include_months_and_values_found_only_on_rejected_applications(app):
    from portfolio.preparation import encode_csv

    sources = unified_sources()
    records = [dict(r, channel="reject_only" if r["decision"] == "0" else "funded")
               for r in rows(sources["applications"])]
    records[2]["application_date"] = "2025-12-01"
    sources["applications"] = encode_csv(records, list(records[0]))
    with TestClient(create_app(app)) as client:
        publish_sources(client, sources)
        controls = client.get("/api/controls").json()
        assert "2025-12-01" in controls["months"]["vintage"]
        assert "reject_only" in controls["fields"]["channel"]["values"]


def test_integral_decimal_decision_codes_do_not_lose_issued_credit():
    sources = unified_sources()
    sources["applications"] = sources["applications"].replace(b",2,POS,", b",2.0,POS,")
    result = assemble(sources, Catalog())
    assert result["report"]["counts"]["applications"] == 4
    assert result["report"]["counts"]["loans"] == 2


def test_unified_credit_key_mapping_also_removes_stale_separate_credit_source(app):
    from test_preparation_v2 import source_fixture

    with TestClient(create_app(app)) as client:
        batch = client.post("/api/preparation/batches", json={"name": "mapped conversion"}).json()
        path = f"/api/preparation/batches/{batch['id']}"
        old = source_fixture()
        old["loans"] = old["loans"].replace(b",1000,", b",9999,")
        for kind, content in old.items():
            assert client.put(path + "/sources/" + kind, content=content).status_code == 200
        for kind, content in unified_sources().items():
            if kind == "applications":
                content = content.replace(b",loan_id,", b",contract_key,")
            assert client.put(path + "/sources/" + kind, content=content).status_code == 200
        response = client.put(path + "/columns", json={"columns": [{
            "source": "applications", "field": "contract_key", "role": "loan_id", "dtype": "TEXT",
        }]})
        assert response.status_code == 200, response.text
        assert "loans" not in client.get(path).json()["sources"]
        built = client.post(path + "/build")
        assert built.status_code == 200, built.text
        assert built.json()["report"]["source_grain"] == "one_application_optional_loan"


def test_registered_bki_feature_can_move_from_separate_file_to_inline_dataset(app):
    from portfolio.preparation import encode_csv

    with TestClient(create_app(app)) as client:
        first = unified_sources() | {"bki": b"application_id,score\nA1,710\nA2,620\n"}
        batch = client.post("/api/preparation/batches", json={"name": "separate bki"}).json()
        path = f"/api/preparation/batches/{batch['id']}"
        for kind, content in first.items():
            assert client.put(path + "/sources/" + kind, content=content).status_code == 200
        assert client.put(path + "/columns", json={"columns": [{"source": "bki", "field": "score", "dtype": "INTEGER", "analytical_enabled": True}]}).status_code == 200
        built = client.post(path + "/build").json()
        assert client.post(f"/api/preparation/builds/{built['id']}/publish").status_code == 200
        second = unified_sources()
        records = [dict(r, bki__score="730" if r["application_id"] == "A1" else "650") for r in rows(second["applications"])]
        second["applications"] = encode_csv(records, list(records[0]))
        batch = client.post("/api/preparation/batches", json={"name": "inline bki"}).json()
        path = f"/api/preparation/batches/{batch['id']}"
        for kind, content in second.items():
            assert client.put(path + "/sources/" + kind, content=content).status_code == 200
        response = client.put(path + "/columns", json={"columns": [{"source": "applications", "field": "bki__score", "dtype": "INTEGER", "analytical_enabled": True}]})
        assert response.status_code == 200, response.text
        built = client.post(path + "/build")
        assert built.status_code == 200, built.text
        built = built.json()
        field = built["report"]["catalog"]["tables"]["loans"]["fields"]["bki__score"]
        assert field["present"] is True
        assert field["source"] == "applications"
        assert "bki__score" in built["report"]["catalog"]["dimensions"]


def test_application_decisions_filter_group_and_expose_rejected_rows(app):
    with TestClient(create_app(app)) as client:
        snapshot = publish_sources(client, unified_sources())["snapshot_id"]
        plan = {"view": "vintage", "metrics": ["application_count", "approval_rate"], "snapshot_id": snapshot}
        endpoint = "/api/analysis-tools/run"

        grouped = client.post(endpoint, json={"plan": plan | {"groups": [{"field": "decision"}]},
                                               "operation": {"kind": "group_table", "actions": [
                                                   {"type": "metrics", "mode": "replace", "ids": ["application_count"]}
                                               ]}})
        assert grouped.status_code == 200, grouped.text
        counts = {row["decision"]: row["application_count"] for row in grouped.json()["data"]["rows"]}
        labels = client.get("/api/catalog").json()["decision"]
        assert counts == {labels["0"]: 1, labels["1"]: 1, labels["2"]: 2}

        rejected = plan | {"filters": [{"field": "decision", "op": "eq", "value": 0}]}
        report = client.post(endpoint, json={"plan": rejected, "operation": {"kind": "analysis"}})
        assert report.status_code == 200, report.text
        first = report.json()["data"]["rows"][0]
        assert first["application_count"] == 1
        assert first["approval_rate"] == 0
        assert first["_evidence"]["approval_rate"]["denominator"] == 1

        sample = client.post(endpoint, json={"plan": rejected, "operation": {
            "kind": "sample", "source": "applications",
            "columns": ["application_id", "application_date", "decision"],
        }})
        assert sample.status_code == 200, sample.text
        assert sample.json()["data"]["rows"] == [
            {"application_id": "A3", "application_date": "2026-01-01", "decision": 0},
        ]
        mixed = client.post(endpoint, json={"plan": rejected | {"metrics": ["issued_loan_count"]},
                                             "operation": {"kind": "analysis"}})
        assert mixed.status_code == 400


def test_unnamed_batches_and_delete_keep_published_snapshot(app):
    with TestClient(create_app(app)) as client:
        ids = []
        for _ in range(2):
            batch = client.post("/api/preparation/batches", json={}).json()
            assert batch["name"] == "Новый набор"
            ids.append(batch["id"])
            prefix = "/api/preparation/batches/" + batch["id"]
            for kind, content in unified_sources().items():
                assert client.put(prefix + "/sources/" + kind, content=content).status_code == 200
            built = client.post(prefix + "/build")
            assert built.status_code == 200, built.text
            build = built.json()
        assert build["report"]["coverage"] == "2026-01-31"
        before = client.get("/api/preparation").json()["batches"]
        assert len({item["name"] for item in before}) == 2
        assert all(item["name"].startswith("Снимок на 31.01.2026") for item in before)
        published = client.post("/api/preparation/builds/" + build["id"] + "/publish")
        assert published.status_code == 200, published.text
        assert client.delete("/api/preparation/batches/" + ids[1]).status_code == 200
        assert client.get("/api/preparation").json()["batches"][0]["id"] == ids[0]
        assert client.get("/api/status").json()["data"]["snapshot_id"] == published.json()["snapshot_id"]
        assert client.delete("/api/preparation/batches/" + ids[0]).status_code == 200
        rejected = client.post("/api/preparation/builds/" + build["id"] + "/publish")
        assert rejected.status_code == 400
        assert client.get("/api/status").json()["data"]["snapshot_id"] == published.json()["snapshot_id"]
