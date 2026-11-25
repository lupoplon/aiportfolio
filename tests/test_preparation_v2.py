"""Preparation v2 contracts through the common assembly/publication boundaries."""

import csv
import io

import pytest

from portfolio.config import Catalog
from portfolio.preparation import assemble, encode_csv


def source_fixture():
    return {
        "applications": b"application_id,customer_id,application_date,decision,product\nA1,C1,2026-01-01,2,POS\nA2,C2,2026-01-01,2,POS\n",
        "loans": b"loan_id,application_id,origination_date,original_principal_amount,interest_rate,original_term_months\nL1,A1,2026-01-01,1000,0.2,12\nL2,A2,2026-01-01,2000,0.2,12\n",
        "monthly": b"loan_id,snapshot_date,principal_balance,status\nL1,2026-01-31,900,active\nL2,2026-01-31,1800,active\n",
        "overdue": b"customer_id,loan_id,overdue_start_date,overdue_end_date\n",
    }


def rows(content):
    return list(csv.DictReader(io.StringIO(content.decode())))


def test_monthly_administrative_default_survives_empty_overdue_journal():
    sources = source_fixture()
    sources["monthly"] = encode_csv(
        [dict(r, days_past_due="90" if r["loan_id"] == "L1" else None)
         for r in rows(sources["monthly"])],
        ["loan_id", "snapshot_date", "principal_balance", "status", "days_past_due"],
    )
    result = assemble(sources, Catalog())
    observed = {r["loan_id"]: r for r in rows(result["tables"]["monthly.csv"])}
    assert observed["L1"]["days_past_due"] == "90"
    assert observed["L2"]["days_past_due"] == "0"
    components = {r["loan_id"]: r for r in result["report"]["overdue"]["components"]}
    assert components["L1"] == {
        "loan_id": "L1", "observation_date": "2026-01-31",
        "dpd_monthly": 90, "dpd_overdue": 0, "dpd_final": 90, "source": "monthly",
    }


def test_monthly_duplicate_keeps_whole_row_with_largest_original_dpd():
    sources = source_fixture()
    observations = [dict(r, days_past_due="0") for r in rows(sources["monthly"])]
    observations[0]["days_past_due"] = "5"
    observations.append(dict(observations[0], days_past_due="10", principal_balance="500"))
    sources["monthly"] = encode_csv(observations, list(observations[0]))
    sources["overdue"] = (
        b"customer_id,loan_id,overdue_start_date,overdue_end_date\n"
        b"C1,L1,2026-01-01,\n"
    )
    result = assemble(sources, Catalog())
    chosen = next(r for r in rows(result["tables"]["monthly.csv"]) if r["loan_id"] == "L1")
    assert chosen["days_past_due"] == "31"
    assert chosen["principal_balance"] == "500"
    assert result["report"]["duplicates"]["monthly"] == 1


def test_invalid_and_unmatched_features_do_not_remove_primary_loans():
    sources = source_fixture()
    sources["features"] = (
        b"application_id,score\nA1,not-a-number\nA2,720\nmissing,600\n"
    )
    result = assemble(sources, Catalog())
    loans = {r["loan_id"]: r for r in rows(result["tables"]["loans.csv"])}
    assert set(loans) == {"L1", "L2"}
    assert loans["L1"]["score"] == ""
    assert loans["L2"]["score"] == "720"
    issues = result["report"]["issues"]
    assert any(i["reason"] == "TYPE_CONFLICT" and i["action"] == "NULL"
               and i["source"] == "features" and i["field"] == "score" for i in issues)
    assert any(i["reason"] == "JOIN_MISSING" and i["action"] == "EXCLUDE"
               and i["source"] == "features" for i in issues)


def test_bad_monthly_fact_is_excluded_without_erasing_loan_or_inventing_zero():
    sources = source_fixture()
    observations = rows(sources["monthly"])
    observations[0]["principal_balance"] = "broken"
    sources["monthly"] = encode_csv(observations, list(observations[0]))
    result = assemble(sources, Catalog())
    assert len(rows(result["tables"]["loans.csv"])) == 2
    assert [r["loan_id"] for r in rows(result["tables"]["monthly.csv"])] == ["L2"]
    quality = result["report"]["quality"]
    assert quality["status"] == "PARTIAL"
    assert {(r["loan_id"], r["observation_date"])
            for r in quality["excluded_observations"]} == {("L1", "2026-01-31")}
    assert any(i["source"] == "monthly" and i["field"] == "principal_balance"
               and i["action"] == "EXCLUDE" for i in result["report"]["issues"])


def test_http_publication_replaces_exact_population_and_preserves_previous_result(app):
    import pytest
    from fastapi.testclient import TestClient
    from portfolio.web import create_app

    with TestClient(create_app(app)) as client:
        sid = client.post("/api/sessions").json()["id"]
        before = client.post("/api/analyze", json={
            "session_id": sid, "plan": {"view": "segments", "metrics": ["issued_amount"]},
        }).json()["analysis"]
        batch = client.post("/api/preparation/batches", json={"name": "exact snapshot"}).json()
        sources = source_fixture()
        observations = [dict(r, days_past_due="90" if r["loan_id"] == "L1" else "0")
                        for r in rows(sources["monthly"])]
        sources["monthly"] = encode_csv(observations, list(observations[0]))
        for kind, content in sources.items():
            response = client.put(
                f"/api/preparation/batches/{batch['id']}/sources/{kind}", content=content,
            )
            assert response.status_code == 200, response.text
        built = client.post(f"/api/preparation/batches/{batch['id']}/build").json()
        published = client.post(f"/api/preparation/builds/{built['id']}/publish")
        assert published.status_code == 200, published.text
        assert published.json()["counts"]["loans"] == 2
        result = client.post("/api/analyze", json={
            "session_id": sid, "plan": {"view": "calendar", "metrics": ["dpd30_balance_rate"],
                "snapshot_id": published.json()["snapshot_id"]},
        }).json()["analysis"]
        assert result["rows"][0]["dpd30_balance_rate"] == pytest.approx(1 / 3)
        assert client.get(f"/api/artifacts/{before['analysis_id']}").json() == before
        assert client.get(f"/api/sessions/{sid}").status_code == 200


def test_conflicting_loan_key_is_excluded_with_dependents_without_changing_decision():
    sources = source_fixture()
    loans = rows(sources["loans"])
    sources["loans"] = encode_csv(loans + [dict(loans[0], original_principal_amount="999")], list(loans[0]))
    result = assemble(sources, Catalog())
    assert [r["loan_id"] for r in rows(result["tables"]["loans.csv"])] == ["L2"]
    assert [r["loan_id"] for r in rows(result["tables"]["monthly.csv"])] == ["L2"]
    apps = {r["application_id"]: r for r in rows(result["tables"]["applications.csv"])}
    assert apps["A1"]["decision"] == "2"
    assert result["report"]["quality"]["unlinked_applications"] == ["A1"]
    assert any(i["source"] == "loans" and i["reason"] == "DUPLICATE_CONFLICT"
               for i in result["report"]["issues"])


def test_conflicting_feature_fields_become_null_but_agreed_fields_survive():
    sources = source_fixture()
    sources["features"] = (
        b"application_id,score,employment_type\n"
        b"A1,700,salaried\nA1,750,salaried\n"
    )
    result = assemble(sources, Catalog())
    row = next(r for r in rows(result["mart"]) if r["loan_id"] == "L1")
    assert row["score"] == ""
    assert row["features__employment_type"] == "salaried"
    assert any(i["source"] == "features" and i["field"] == "score"
               and i["reason"] == "DUPLICATE_CONFLICT" and i["action"] == "NULL"
               for i in result["report"]["issues"])


@pytest.mark.parametrize("source,field,value", [
    ("applications", "decision", "unknown"),
    ("loans", "original_principal_amount", "-5"),
    ("loans", "origination_date", "not-a-date"),
])
def test_invalid_core_object_does_not_stop_valid_credit(source, field, value):
    sources = source_fixture()
    records = rows(sources[source])
    records[0][field] = value
    sources[source] = encode_csv(records, list(records[0]))
    result = assemble(sources, Catalog())
    assert [r["loan_id"] for r in rows(result["tables"]["loans.csv"])] == ["L2"]
    assert result["report"]["quality"]["status"] == "PARTIAL"
    assert any(i["source"] == source and i["field"] == field
               and i["action"] == "EXCLUDE" for i in result["report"]["issues"])


def publish_sources(client, sources):
    batch = client.post("/api/preparation/batches", json={"name": "snapshot"}).json()
    for kind, content in sources.items():
        response = client.put(f"/api/preparation/batches/{batch['id']}/sources/{kind}", content=content)
        assert response.status_code == 200, response.text
    built = client.post(f"/api/preparation/batches/{batch['id']}/build")
    assert built.status_code == 200, built.text
    result = client.post(f"/api/preparation/builds/{built.json()['id']}/publish")
    assert result.status_code == 200, result.text
    return result.json()


def test_cleaning_does_not_create_monitor_recovery_when_bad_credit_disappears(app, monkeypatch):
    from fastapi.testclient import TestClient
    from portfolio.web import create_app

    monkeypatch.setenv("EDA_MVP_ENABLED", "1")
    sources = source_fixture()
    observations = []
    for at in ["2026-01-31", "2026-02-28", "2026-03-31", "2026-04-30", "2026-05-31"]:
        observations += [dict(r, snapshot_date=at, days_past_due="90" if r["loan_id"] == "L1" else "0")
                         for r in rows(sources["monthly"])]
    sources["monthly"] = encode_csv(observations, list(observations[0]))
    with TestClient(create_app(app)) as client:
        first = publish_sources(client, sources)
        sid = client.post("/api/sessions").json()["id"]
        client.post("/api/analyze", json={"session_id": sid, "plan": {
            "view": "segments", "metrics": ["npl30_4mob"], "snapshot_id": first["snapshot_id"],
        }})
        draft = client.post("/api/actions", json={"session_id": sid, "request": {
            "kind": "monitor_rule", "action": "draft", "metric": "npl30_4mob",
            "threshold": 0.2, "min_n": 1,
        }}).json()["data"]
        activated = client.post("/api/actions", json={"session_id": sid, "request": {
            "kind": "monitor_rule", "action": "activate", "monitor_id": draft["monitor_id"],
        }})
        assert activated.status_code == 200, activated.text
        assert client.get("/api/alerts").json()["evaluations"][-1]["status"] == "BREACHED"
        loans = rows(sources["loans"])
        sources["loans"] = encode_csv(loans + [dict(loans[0], original_principal_amount="999")], list(loans[0]))
        second = publish_sources(client, sources)
        data = client.get("/api/alerts").json()
        latest = data["evaluations"][-1]
        assert latest["snapshot_id"] == second["snapshot_id"]
        assert latest["status"] == "INSUFFICIENT_DATA"
        assert latest["reason"] == "DATA_QUALITY_CHANGED"
        assert [a["type"] for a in data["alerts"]] == ["breached"]


@pytest.mark.parametrize("changes", [
    {"days_past_due": "-1"},
    {"days_past_due": "not-a-number"},
    {"snapshot_date": "not-a-date"},
    {"snapshot_date": "2026-01-30"},
    {"customer_id": "wrong"},
    {"status": "closed"},
])
def test_invalid_monthly_targets_remain_unknown_and_do_not_stop_other_credit(changes):
    sources = source_fixture()
    observations = rows(sources["monthly"])
    observations[0].update(changes)
    headers = list(dict.fromkeys([*observations[0], *observations[1]]))
    sources["monthly"] = encode_csv(observations, headers)
    result = assemble(sources, Catalog())
    assert [r["loan_id"] for r in rows(result["tables"]["monthly.csv"])] == ["L2"]
    assert len(rows(result["tables"]["loans.csv"])) == 2
    assert result["report"]["quality"]["status"] == "PARTIAL"


def test_gap_in_cumulative_history_is_unavailable_but_issuance_still_works(app):
    from fastapi.testclient import TestClient
    from portfolio.web import create_app

    sources = source_fixture()
    observations = []
    for at in ["2026-01-31", "2026-02-28", "2026-03-31"]:
        observations += [dict(r, snapshot_date=at, days_past_due="0")
                         for r in rows(sources["monthly"])]
    observations = [r for r in observations if (r["loan_id"], r["snapshot_date"]) != ("L1", "2026-02-28")]
    sources["monthly"] = encode_csv(observations, list(observations[0]))
    with TestClient(create_app(app)) as client:
        published = publish_sources(client, sources)
        sid = client.post("/api/sessions").json()["id"]
        result = client.post("/api/analyze", json={"session_id": sid, "plan": {
            "view": "segments", "metrics": ["vintage_dpd30_amount_rate"], "horizon": 2,
            "snapshot_id": published["snapshot_id"],
        }}).json()["analysis"]
        assert result["rows"][0]["vintage_dpd30_amount_rate"] is None
        assert result["rows"][0]["_evidence"]["vintage_dpd30_amount_rate"]["status"] == "MISSING_OBSERVATION"
        issuance = client.post("/api/analyze", json={"session_id": sid, "plan": {
            "view": "segments", "metrics": ["issued_amount"], "snapshot_id": published["snapshot_id"],
        }}).json()["analysis"]
        assert issuance["rows"][0]["issued_amount"] == 3000
        assert issuance["quality"]["status"] == "PARTIAL"


@pytest.mark.parametrize("episodes,reason", [
    (b"C1,L1,2026-01-10,2026-01-09\n", "INVALID_INTERVAL"),
    (b"wrong,L1,2026-01-01,\n", "CUSTOMER_MISMATCH"),
    (b"C1,L1,2026-01-01,\nC1,L1,2026-01-10,\n", "OVERLAPPING_INTERVALS"),
])
def test_invalid_overdue_does_not_become_zero_dpd(episodes, reason):
    sources = source_fixture()
    sources["overdue"] += episodes
    result = assemble(sources, Catalog())
    assert [r["loan_id"] for r in rows(result["tables"]["monthly.csv"])] == ["L2"]
    assert len(rows(result["tables"]["loans.csv"])) == 2
    assert any(i["source"] == "overdue" and i["reason"] == reason
               for i in result["report"]["issues"])


def test_future_feature_values_are_null_without_discarding_primary_objects():
    sources = source_fixture()
    sources["features"] = b"application_id,score,as_of\nA1,789,2099-01-01\n"
    result = assemble(sources, Catalog())
    assert len(rows(result["tables"]["loans.csv"])) == 2
    assert rows(result["tables"]["loans.csv"])[0]["score"] == ""
    assert any(i["reason"] == "FUTURE_FEATURE" and i["action"] == "NULL"
               for i in result["report"]["issues"])


def test_preparation_keeps_full_dpd_audit_download_with_bounded_ui_preview(app):
    import calendar
    from fastapi.testclient import TestClient
    from portfolio.web import create_app

    sources = source_fixture()
    observations = []
    for year in range(2026, 2032):
        for month in range(1, 13):
            at = f"{year}-{month:02d}-{calendar.monthrange(year, month)[1]}"
            observations += [dict(r, snapshot_date=at) for r in rows(sources["monthly"])]
    sources["monthly"] = encode_csv(observations, list(observations[0]))
    with TestClient(create_app(app)) as client:
        batch = client.post("/api/preparation/batches", json={"name": "bounded preview"}).json()
        for kind, content in sources.items():
            response = client.put(f"/api/preparation/batches/{batch['id']}/sources/{kind}", content=content)
            assert response.status_code == 200, response.text
        built = client.post(f"/api/preparation/batches/{batch['id']}/build").json()
        assert len(built["report"]["overdue"]["components"]) <= 100
        assert built["report"]["overdue"]["component_count"] == 144
        full = client.get(f"/api/preparation/builds/{built['id']}/dpd_components.csv")
        assert full.status_code == 200, full.text
        assert len(rows(full.content)) == 144
        assert client.get(f"/api/preparation/builds/{built['id']}/data_issues.csv").status_code == 200


def test_all_risk_targets_can_be_unknown_while_valid_issuances_remain_available(app):
    from fastapi.testclient import TestClient
    from portfolio.web import create_app

    sources = source_fixture()
    observations = [dict(r, days_past_due="broken") for r in rows(sources["monthly"])]
    sources["monthly"] = encode_csv(observations, list(observations[0]))
    with TestClient(create_app(app)) as client:
        published = publish_sources(client, sources)
        assert published["counts"]["monthly"] == 0
        sid = client.post("/api/sessions").json()["id"]
        for metric, view, expected in [("issued_amount", "segments", 3000), ("dpd30_balance_rate", "calendar", None)]:
            result = client.post("/api/analyze", json={"session_id": sid, "plan": {
                "view": view, "metrics": [metric], "snapshot_id": published["snapshot_id"],
            }})
            assert result.status_code == 200, result.text
            assert result.json()["analysis"]["rows"][0][metric] == expected


@pytest.mark.parametrize("episode", [
    b"C1,unknown,2026-01-01,\n",
    b"C1,,2026-01-01,\n",
])
def test_unassignable_overdue_does_not_certify_zero_risk_for_other_loans(episode):
    sources = source_fixture()
    sources["overdue"] += episode
    result = assemble(sources, Catalog())
    assert rows(result["tables"]["monthly.csv"]) == []
    assert len(rows(result["tables"]["loans.csv"])) == 2
    assert result["report"]["quality"]["overdue_unknown_scope"] is True


def test_cleaning_journal_uses_original_csv_line_after_key_sorting():
    sources = source_fixture()
    observations = rows(sources["monthly"])
    observations[0]["principal_balance"] = "broken"
    observations.reverse()
    sources["monthly"] = encode_csv(observations, list(observations[0]))
    result = assemble(sources, Catalog())
    defect = next(i for i in result["report"]["issues"]
                  if i["source"] == "monthly" and i["field"] == "principal_balance")
    assert defect["row"] == 3


def test_new_feature_can_be_configured_published_and_used_by_ui_and_chat(app, monkeypatch):
    monkeypatch.setenv("EDA_MVP_ENABLED", "1")
    from fastapi.testclient import TestClient
    from portfolio.web import create_app

    sources = source_fixture()
    sources["features"] = b"application_id,utilization\nA1,0.2\nA2,0.8\n"
    with TestClient(create_app(app)) as client:
        batch = client.post("/api/preparation/batches", json={"name": "new feature"}).json()
        for kind, content in sources.items():
            response = client.put(f"/api/preparation/batches/{batch['id']}/sources/{kind}", content=content)
            assert response.status_code == 200, response.text
        columns_url = f"/api/preparation/batches/{batch['id']}/columns"
        profile = client.get(columns_url)
        assert profile.status_code == 200, profile.text
        feature = next(c for c in profile.json()["columns"]
                       if c["source"] == "features" and c["field"] == "utilization")
        assert feature["present"] and feature["dtype"] == "REAL"
        configured = client.put(columns_url, json={"columns": [{
            "source": "features", "field": "utilization", "dtype": "REAL",
            "analytical_enabled": True, "discovery_enabled": False,
            "title": "Утилизация", "unit": "ratio",
        }]})
        assert configured.status_code == 200, configured.text
        build = client.post(f"/api/preparation/batches/{batch['id']}/build")
        assert build.status_code == 200, build.text
        published = client.post(f"/api/preparation/builds/{build.json()['id']}/publish")
        assert published.status_code == 200, published.text
        field = feature["logical_name"]
        assert field in client.get("/api/catalog").json()["dimensions"]
        sid = client.post("/api/sessions").json()["id"]
        result = client.post("/api/analyze", json={"session_id": sid, "plan": {
            "view": "segments", "metrics": ["issued_amount"],
            "groups": [{"field": field}], "snapshot_id": published.json()["snapshot_id"],
        }})
        assert result.status_code == 200, result.text
        analysis = result.json()["analysis"]
        assert {r[field]: r["issued_amount"] for r in analysis["rows"]} == {"0.2": 1000, "0.8": 2000}
        app.provider.queue.append({"kind": "analysis", "actions": []})
        chat = client.post("/api/chat", json={"session_id": sid, "message": "Пересчитай текущий анализ"})
        assert chat.status_code == 200, chat.text
        assert chat.json()["analysis"]["rows"] == analysis["rows"]

        scan = client.post("/api/analysis-tools/run", json={
            "plan": {"view": "segments", "metrics": ["npl30_4mob"]},
            "snapshot_id": published.json()["snapshot_id"],
            "operation": {"kind": "discover_segments", "features": [field]},
        })
        # The single feature switch now admits both slicing and discovery.
        assert scan.status_code == 200, scan.text
        next_snapshot = publish_sources(client, source_fixture())
        missing = client.post("/api/analyze", json={"session_id": sid, "plan": {
            "view": "segments", "metrics": ["issued_amount"], "groups": [{"field": field}],
            "snapshot_id": next_snapshot["snapshot_id"],
        }})
        assert missing.status_code == 400
        assert "FIELD_ABSENT" in missing.json()["detail"]
        assert client.get(f"/api/artifacts/{analysis['analysis_id']}").json() == analysis

    from portfolio.data import Repository
    from portfolio.service import Application

    restarted = Application(Repository(app.repo.path, Catalog()), app.provider)
    try:
        restored = restarted.analyze(restarted.new_session()["id"], {
            "view": "segments", "metrics": ["issued_amount"], "groups": [{"field": field}],
            "snapshot_id": analysis["snapshot_id"],
        })["analysis"]
        assert restored["analysis_id"] == analysis["analysis_id"]
        assert restarted.repo.catalog.field(field)[1]["present"] is False
    finally:
        restarted.checkpoint_conn.close()
        restarted.repo.db.close()


def test_disabling_configured_feature_removes_it_from_new_snapshot_controls(app, monkeypatch):
    monkeypatch.setenv("EDA_MVP_ENABLED", "1")
    from fastapi.testclient import TestClient
    from portfolio.web import create_app

    with TestClient(create_app(app)) as client:
        sources = source_fixture() | {"features": b"application_id,x\nA1,1\nA2,2\n"}
        batch = client.post("/api/preparation/batches", json={"name": "feature lifecycle"}).json()
        for kind, content in sources.items():
            assert client.put(f"/api/preparation/batches/{batch['id']}/sources/{kind}", content=content).status_code == 200
        url = f"/api/preparation/batches/{batch['id']}"
        setting = {"source": "features", "field": "x", "dtype": "INTEGER", "analytical_enabled": True}
        assert client.put(url+"/columns", json={"columns": [setting]}).status_code == 200
        first = client.post(url+"/build").json()
        assert client.post(f"/api/preparation/builds/{first['id']}/publish").status_code == 200
        assert "features__x" in client.get("/api/catalog").json()["dimensions"]
        sid = client.post("/api/sessions").json()["id"]
        draft = client.post("/api/actions", json={"session_id": sid, "request": {
            "kind": "monitor_rule", "action": "draft", "metric": "npl30_4mob", "min_n": 1,
            "predicate": [{"field": "features__x", "op": "eq", "value": 1}],
        }}).json()["data"]
        assert client.post("/api/actions", json={"session_id": sid, "request": {
            "kind": "monitor_rule", "action": "activate", "monitor_id": draft["monitor_id"],
        }}).status_code == 200
        setting["analytical_enabled"] = False
        assert client.put(url+"/columns", json={"columns": [setting]}).status_code == 200
        second = client.post(url+"/build").json()
        assert client.post(f"/api/preparation/builds/{second['id']}/publish").status_code == 200
        assert "features__x" not in client.get("/api/catalog").json()["dimensions"]
        assert client.get("/api/alerts").json()["evaluations"][-1]["reason"] == "ANALYSIS_INPUT_UNAVAILABLE"


@pytest.mark.parametrize("source,role,field,dtype", [
    ("loans", "origination_date", "issue_date", "DATE"),
    ("loans", "loan_id", "credit_id", "TEXT"),
    ("monthly", "snapshot_date", "report_date", "DATE"),
    ("applications", "application_id", "request_id", "TEXT"),
])
def test_source_column_can_be_bound_to_registered_system_role_without_changing_formula(app, source, role, field, dtype):
    from fastapi.testclient import TestClient
    from portfolio.web import create_app

    sources = source_fixture()
    sources[source] = sources[source].replace(role.encode(), field.encode())
    with TestClient(create_app(app)) as client:
        batch = client.post("/api/preparation/batches", json={"name": "renamed date"}).json()
        url = f"/api/preparation/batches/{batch['id']}"
        for kind, content in sources.items():
            response = client.put(url+"/sources/"+kind, content=content)
            assert response.status_code == 200, response.text
        configured = client.put(url+"/columns", json={"columns": [{
            "source": source, "field": field, "dtype": dtype, "role": role,
        }]})
        assert configured.status_code == 200, configured.text
        built = client.post(url+"/build")
        assert built.status_code == 200, built.text
        published = client.post(f"/api/preparation/builds/{built.json()['id']}/publish")
        assert published.status_code == 200, published.text
        sid = client.post("/api/sessions").json()["id"]
        result = client.post("/api/analyze", json={"session_id": sid, "plan": {
            "view": "segments", "metrics": ["issued_amount"], "snapshot_id": published.json()["snapshot_id"],
        }})
        assert result.json()["analysis"]["rows"][0]["issued_amount"] == 3000


@pytest.mark.parametrize("defect", ["customer", "decision", "date"])
def test_invalid_loan_relationship_excludes_only_affected_credit(defect):
    sources = source_fixture()
    applications = rows(sources["applications"])
    loans = rows(sources["loans"])
    if defect == "customer":
        loans = [dict(r, customer_id="WRONG" if r["loan_id"] == "L1" else "C2") for r in loans]
    elif defect == "decision":
        applications[0]["decision"] = "1"
    else:
        applications[0]["application_date"] = "2026-01-02"
    sources["applications"] = encode_csv(applications, list(applications[0]))
    sources["loans"] = encode_csv(loans, list(loans[0]))
    result = assemble(sources, Catalog())
    assert [r["loan_id"] for r in rows(result["tables"]["loans.csv"])] == ["L2"]
    assert [r["loan_id"] for r in rows(result["tables"]["monthly.csv"])] == ["L2"]
    assert any(i["source"] == "loans" and i["reason"] == "RELATIONSHIP_INVALID" for i in result["report"]["issues"])


def test_conflicting_auxiliary_attribute_is_unknown_without_losing_loans():
    sources = source_fixture()
    applications = [dict(r, score="600") for r in rows(sources["applications"])]
    sources["applications"] = encode_csv(applications, list(applications[0]))
    sources["features"] = b"application_id,score\nA1,650\n"
    result = assemble(sources, Catalog())
    loans = {r["loan_id"]: r for r in rows(result["tables"]["loans.csv"])}
    assert loans["L1"]["score"] == ""
    assert loans["L2"]["score"] == "600"
    assert any(i["reason"] == "VALUE_CONFLICT" and i["action"] == "NULL" for i in result["report"]["issues"])


def test_registered_optional_field_disappearance_is_explicit_in_built_catalog():
    from portfolio.columns import catalog_for_columns, profile
    base = Catalog()
    settings = [{"source": "applications", "field": "score", "role": "score",
                 "dtype": "INTEGER", "analytical_enabled": True, "discovery_enabled": False,
                 "title": "Скор", "unit": "number"}]
    columns = profile({"applications": (["application_id"], [])}, base, settings)
    configured = catalog_for_columns(base, columns)
    assert configured.tables["loans"]["fields"]["score"]["present"] is False
    assert configured.tables["loans"]["fields"]["score"]["discovery_enabled"] is False
    settings[0]["analytical_enabled"] = False
    disabled = catalog_for_columns(base, profile({"applications": (["score"], [])}, base, settings))
    assert "score" not in disabled.data["dimensions"]


def test_observation_after_closed_credit_is_excluded_without_aborting_build():
    sources = source_fixture()
    observations = rows(sources["monthly"])
    observations[0].update(status="closed", principal_balance="0")
    observations.append(dict(observations[0], snapshot_date="2026-02-28", status="active", principal_balance="100"))
    observations.append(dict(observations[1], snapshot_date="2026-02-28"))
    sources["monthly"] = encode_csv(observations, list(observations[0]))
    result = assemble(sources, Catalog())
    observed = rows(result["tables"]["monthly.csv"])
    assert len(observed) == 3
    assert not any(r["loan_id"] == "L1" and r["snapshot_date"] == "2026-02-28" for r in observed)
    assert any(i["reason"] == "AFTER_CLOSURE" for i in result["report"]["issues"])
