"""Validate that the shared scenario catalogue remains complete and readable."""

import json
import os
from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path

import pytest

from portfolio.contracts import Plan
from portfolio.demo import bundles


def test_golden_dataset_has_distinct_complete_dialogues():
    dataset = json.loads(
        (Path(__file__).resolve().parents[1] / "scenarios/golden.json").read_text()
    )
    scenarios = dataset["existing"] + dataset["new_scenarios"]
    assert len({scenario["id"] for scenario in scenarios}) == len(scenarios)
    assert len(dataset["existing"]) == 5 and len(dataset["new_scenarios"]) == 10
    for scenario in scenarios:
        steps = scenario["steps"]
        assert [step["number"] for step in steps] == list(range(1, len(steps) + 1))
        assert all(step["message"] and step["expected"] for step in steps)
        assert all(step.get("check", {}).get("kind") for step in steps)
    assert all(5 <= len(scenario["steps"]) <= 10 for scenario in dataset["new_scenarios"])


def test_live_scenarios_reference_executable_checks():
    dataset = json.loads(
        (Path(__file__).resolve().parents[1] / "scenarios/golden.json").read_text()
    )
    assert len(dataset["live_scenarios"]) == 11
    assert all(entry["messages"] and entry["assertions"] for entry in dataset["live_scenarios"])


def normalized(key, value):
    """Compare analytical meaning, ignoring order and user-facing interval labels."""
    if key == "metrics":
        return sorted(value)
    if key == "groups":
        return sorted(
            (
                g["field"],
                g.get("kind", "category"),
                g.get("width") if g.get("kind") == "bucket" else None,
                g.get("origin", 0) if g.get("kind") == "bucket" else None,
                tuple(
                    sorted(
                        (
                            (b.get("lower"), b.get("upper")) if isinstance(b, dict) else tuple(b)
                            for b in g.get("bands", [])
                        ),
                        key=str,
                    )
                ),
            )
            for g in value
        )
    if key == "filters":
        clauses = []
        for condition in value:
            c = dict(condition)
            if c["op"] == "in" and len(c["value"]) == 1:
                c.update(op="eq", value=c["value"][0])
            if isinstance(c.get("value"), list):
                c["value"] = sorted(c["value"])
            clauses.append(json.dumps(c, sort_keys=True, ensure_ascii=False))
        return sorted(clauses)
    return value


def sql_expected(app, name):
    """Independent Python counts from facts, not the model SQL or SqlTool scopes."""
    loans = app.engine._rows("loans")
    monthly = app.engine._rows("monthly")
    latest = max(r["snapshot_date"] for r in monthly)
    ids = {
        r["loan_id"]
        for r in monthly
        if r["snapshot_date"] == latest and r["status"] == app.repo.catalog.data["active_status"]
    }
    pos = [r for r in loans if r["loan_id"] in ids and r["product"] == "POS"]
    selected = [r for r in pos if r["score"] is not None and r["score"] < 500]
    if name == "active_customers":
        return [[len({r["customer_id"] for r in selected})]]
    if name == "active_loans":
        return [[len(selected)]]
    if name == "multiple_loans":
        return [[sum(n >= 2 for n in Counter(r["customer_id"] for r in selected).values())]]
    if name == "missing_salary":
        return [[sum(r["monthly_salary"] is None for r in selected)]]
    if name == "salary_quality":
        missing = sum(r["monthly_salary"] is None for r in selected)
        return [[missing, missing / len(selected), sum(r["monthly_salary"] == 0 for r in selected)]]
    if name == "missing_score_pos":
        return [[sum(r["score"] is None for r in pos)]]
    if name == "missing_score_regions":
        counts = Counter(r["region"] for r in pos if r["score"] is None)
        return [[region, count] for region, count in sorted(counts.items())]
    if name == "decisions_quarter":
        apps = app.engine._rows("applications")
        counts = Counter(
            r["decision"]
            for r in apps
            if r["product"] == "POS" and "2026-04-01" <= r["application_date"] < "2026-07-01"
        )
        return [[decision, count] for decision, count in sorted(counts.items())]
    if name == "unlinked_approved":
        links = {r["application_id"] for r in loans}
        return [
            [
                sum(
                    r["application_id"] not in links
                    for r in app.engine._rows("applications")
                    if r["product"] == "POS"
                    and r["decision"] == 2
                    and "2026-04-01" <= r["application_date"] < "2026-07-01"
                )
            ]
        ]
    if name == "duplicate_monthly":
        return []
    raise AssertionError("Unknown reference count: " + name)


def check_step(app, before, result, check):
    assert set(check) <= {
        "kind",
        "plan",
        "comparison",
        "sources",
        "rule",
        "saved_rule",
        "numbers",
        "sql_contract",
        "monitor",
        "derived",
        "event",
        "bundle",
        "correct_history",
        "coverage",
        "ranking",
    }
    assert set(check.get("plan", {})) <= set(Plan.model_fields) | {"metrics_add"}
    kinds = check["kind"] if isinstance(check["kind"], list) else [check["kind"]]
    assert result["kind"] in kinds, result.get("message", result)
    wanted = deepcopy(before)
    patch = check.get("plan", {}) | check.get("comparison", {}).get("plan", {})
    wanted.update({k: v for k, v in patch.items() if k != "metrics_add"})
    if "metrics_add" in patch:
        wanted["metrics"] = list(dict.fromkeys(wanted["metrics"] + patch["metrics_add"]))
    actual = result["plan"]
    if "ranking" in check:
        assert actual["rank_date"] in {None, check["ranking"]["date"]}
        assert result["analysis"]["ranking"] == check["ranking"]
        wanted["rank_date"] = actual["rank_date"]
    if check.get("derived") == "worst_old_region":
        totals = defaultdict(float)
        loans = {r["loan_id"]: r for r in app.engine._rows("loans")}
        latest = max(r["snapshot_date"] for r in app.engine._rows("monthly"))
        for row in app.engine._rows("monthly"):
            loan = loans[row["loan_id"]]
            if (
                row["snapshot_date"] == latest
                and loan["product"] == "POS"
                and loan["origination_date"] < "2025-01-01"
                and row["days_past_due"] >= 30
            ):
                totals[loan["region"]] += row["principal_balance"]
        chosen = [
            f["value"] for f in actual["filters"] if f["field"] == "region" and f["op"] == "eq"
        ]
        assert len(chosen) == 1 and totals[chosen[0]] == max(totals.values())
        wanted["filters"] += [
            {"field": "region", "op": "eq", "value": chosen[0]},
            {"field": "origination_date", "op": "lt", "value": "2025-01-01"},
        ]
    if check.get("derived") in {"anomaly_evidence", "anomaly_selection"}:
        context = app.session(result["session_id"]).get("anomaly_context", {})
        flagged = [r for r in context.get("report", {}).get("rows", []) if r["flag"]]
        if not flagged:
            assert result["kind"] == "reply", "No flagged candidates: must not invent a selection"
        elif check["derived"] == "anomaly_evidence":
            assert result["kind"] == "comparison"
            assert all("portfolio_principal_balance:end" in row for row in result["data"]["rows"])
        else:
            assert result["kind"] == "analysis"
            assert actual["filters"], "Select a real candidate with explicit conditions"
            candidate_plan = Plan.model_validate(before)
            frame = app.engine.run(candidate_plan)["rows"]
            fields = [group.field for group in candidate_plan.groups]
            target, start = context["report"]["target"], context["report"]["rows"][0]["window"][0]
            values = {
                (row["period"], tuple(row[field] for field in fields)): row[
                    "dpd30_principal_balance"
                ]
                for row in frame
            }
            scores = {
                tuple(row["groups"][field] for field in fields): values.get(
                    (target, tuple(row["groups"][field] for field in fields)), 0
                )
                - values.get((start, tuple(row["groups"][field] for field in fields)), 0)
                for row in flagged
            }
            selected = app.engine.selected(Plan.model_validate(actual))
            keys = {
                tuple(app.engine._label(loan, group) for group in candidate_plan.groups)
                for loan in selected
            }
            assert len(keys) == 1 and next(iter(keys)) in scores
            chosen = next(iter(keys))
            assert scores[chosen] == max(scores.values())
            complete = {
                loan["loan_id"]
                for loan in app.engine.selected(candidate_plan)
                if tuple(app.engine._label(loan, group) for group in candidate_plan.groups)
                == chosen
            }
            assert {loan["loan_id"] for loan in selected} == complete
            wanted["filters"] = actual["filters"]
    for key, value in wanted.items():
        assert normalized(key, actual[key]) == normalized(key, value), (key, value, actual[key])
    if check.get("sources"):
        assert result["sources"]
    if "numbers" in check:
        import sqlglot
        from sqlglot import exp

        tree = sqlglot.parse_one(result["data"]["sql"], read="sqlite")
        contract = check.get("sql_contract", {})
        assert set(contract.get("tables", [])) <= {table.name for table in tree.find_all(exp.Table)}
        assert {name.lower() for name in contract.get("columns", [])} <= {
            column.name.lower() for column in tree.find_all(exp.Column)
        }
        if contract.get("group"):
            assert list(tree.find_all(exp.Group))
        rows = result["data"]["rows"]
        expected = sql_expected(app, check["numbers"])
        if check["numbers"] == "duplicate_monthly":
            assert not rows or all(all(v == 0 for v in row.values()) for row in rows)
        elif check["numbers"] == "salary_quality":
            assert len(rows) == 1
            values = list(rows[0].values())
            assert all(
                any(isinstance(v, (int, float)) and v == pytest.approx(n) for v in values)
                for n in expected[0]
            )
        else:
            assert len(rows) == len(expected), (rows, expected)
            values = [list(row.values()) for row in rows]
            assert sorted([sorted(r, key=str) for r in values], key=str) == sorted(
                [sorted(r, key=str) for r in expected], key=str
            ), (rows, expected)
    if "rule" in check:
        report = result["report"]
        for key, value in check["rule"].items():
            assert report["rule"][key] == value, report["rule"]
        if report["rule"].get("scope") == "period":
            assert "analysis" in report and "chart_analysis" in report
            for row in report["analysis"]["rows"]:
                evidence = row["_evidence"][report["rule"]["metric"]]
                assert evidence["sample"] >= report["rule"]["min_sample"]
                assert evidence["value"] > report["rule"]["threshold"]
        for row in report["rows"]:
            if any(
                v is None or n is None or n < report["rule"]["min_sample"]
                for v, n in zip(row["values"], row["samples"])
            ):
                assert row["flag"] is None and row["status"] == "INSUFFICIENT_DATA"
            if row["flag"] is not None:
                assert min(row["samples"]) >= report["rule"]["min_sample"]
                if report["rule"]["op"] == "ci_mean":
                    import statistics

                    from scipy.stats import t

                    assert len(row["values"]) == 13
                    mean = statistics.mean(row["values"][:-1])
                    upper = mean + t.ppf(0.975, 11) * statistics.stdev(row["values"][:-1]) / 12**0.5
                    assert row["mean"] == pytest.approx(mean)
                    assert row["upper"] == pytest.approx(upper)
                    assert row["flag"] == (row["values"][-1] > upper)
    if "comparison" in check:
        spec, data = check["comparison"], result["data"]
        arguments = next(
            event["arguments"]
            for event in app.inspect(result["session_id"])["traces"]
            if event["kind"] == "tool"
            and event.get("stage") == "comparison"
            and event.get("status") == "started"
        )
        assert arguments["min_sample"] == spec.get("min_sample", 0)
        for condition in spec.get("conditions", []):
            assert condition in arguments.get("conditions", [])
        from portfolio.data import add_month

        assert data["from"] == add_month(data["to"], -spec["months_back"])
        for row in data["rows"]:
            for metric in spec["metrics"]:
                assert metric in row
                if row[metric] is not None:
                    assert row[metric] == pytest.approx(
                        row[metric + ":end"] - row[metric + ":start"]
                    )
                    assert min(
                        row[metric + ":sample_start"], row[metric + ":sample_end"]
                    ) >= spec.get("min_sample", 0)
    if check.get("saved_rule"):
        rules = app.repo.objects("rule")
        assert rules
        assert any(
            r["value"]["condition"]["op"] == "consecutive_increase"
            and r["value"]["condition"]["steps"] == 3
            and r["value"]["condition"]["min_sample"] == 200
            for r in rules
        )
    if "monitor" in check:
        spec = check["monitor"]
        monitors = {r["name"]: r for r in app.monitors()}
        assert (spec["name"] in monitors) == spec["exists"], list(monitors)
        if spec["exists"]:
            record = monitors[spec["name"]]
            saved = record["value"]["plan"]
            for key in ("metrics", "filters"):
                if key in spec:
                    assert normalized(key, saved[key]) == normalized(key, spec[key])
                if spec.get("same_as_plan"):
                    assert normalized(key, saved[key]) == normalized(key, actual[key])
            if "coverage" in spec:
                assert record["evaluation"]["analysis"]["coverage"] == spec["coverage"]


def corrected_bundle(data):
    """One factual historical correction, through the real import boundary."""
    import csv
    import io
    import zipfile

    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(output, "w") as target:
        for name in source.namelist():
            content = source.read(name)
            if name == "monthly.csv":
                reader = csv.DictReader(io.StringIO(content.decode()))
                rows, fields = list(reader), reader.fieldnames
                loans = list(csv.DictReader(io.StringIO(source.read("loans.csv").decode())))
                candidates = {
                    r["loan_id"]
                    for r in loans
                    if r["product"] == "POS" and r["score"] and float(r["score"]) < 500
                }
                row = next(
                    r
                    for r in rows
                    if r["loan_id"] in candidates
                    and r["snapshot_date"].startswith("2026-06")
                    and float(r["principal_balance"]) > 0
                    and int(r["days_past_due"]) >= 30
                )
                row["principal_balance"] = str(round(float(row["principal_balance"]) * 0.9, 2))
                text = io.StringIO()
                writer = csv.DictWriter(text, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)
                content = text.getvalue().encode()
            target.writestr(name, content)
    return output.getvalue()


DATASET = json.loads((Path(__file__).resolve().parents[1] / "scenarios/golden.json").read_text())
SCENARIOS = DATASET["new_scenarios"] + DATASET["existing"]


@pytest.mark.skipif(
    os.getenv("PORTFOLIO_LIVE_TEST") != "1", reason="Live GigaChat tests are opt-in"
)
@pytest.mark.parametrize(
    "workspace,scenario",
    [(s.get("fixture", {}), s) for s in SCENARIOS],
    ids=[s["id"] for s in SCENARIOS],
    indirect=["workspace"],
)
def test_golden_dialogue(workspace, scenario, tmp_path):
    app = workspace
    config = scenario.get("fixture", {})
    for rule in config.get("rules", []):
        app.repo.save(
            "rule",
            rule["name"],
            {
                "condition": rule["condition"],
                "metric_version": app.repo.catalog.metrics[rule["condition"]["metric"]]["version"],
            },
        )
    sid = app.new_session()["id"]
    if "plan" in config:
        app.analyze(sid, Plan.model_validate(config["plan"]))
    baselines = {}
    for step in scenario["steps"]:
        check = step["check"]
        if check.get("event") == "new_session":
            sid = app.new_session()["id"]
        before = deepcopy(app.session(sid)["plan"])
        result, failure = None, None
        try:
            if check.get("event") == "upload":
                data = bundles(app.repo.catalog, count=config.get("count", 360))[check["bundle"]]
                if check.get("correct_history"):
                    data = corrected_bundle(data)
                previous = deepcopy(app.monitors())
                result = {"kind": "upload", **app.upload(data), "plan": app.session(sid)["plan"]}
                assert result["coverage"] == check["coverage"]
                if check.get("correct_history"):
                    for old, new in zip(previous, app.monitors()):
                        left = next(
                            r
                            for r in old["evaluation"]["analysis"]["rows"]
                            if r["period"] == "2026-06-01"
                        )
                        right = next(
                            r
                            for r in new["evaluation"]["analysis"]["rows"]
                            if r["period"] == "2026-06-01"
                        )
                        assert left["dpd30_principal_balance"] != right["dpd30_principal_balance"]
            else:
                result = app.turn(sid, step["message"])
            check_step(app, before, result, check)
            for monitor in app.repo.objects("monitor"):
                name, baseline = monitor["name"], monitor["value"]["baseline"]
                assert baselines.setdefault(name, deepcopy(baseline)) == baseline
        except Exception as exc:
            failure = str(exc)
            raise AssertionError(
                f"{scenario['id']}, step {step['number']}: {step['message']}\n{failure}"
            ) from exc
        finally:
            with (tmp_path / "golden-results.jsonl").open("a") as stream:
                stream.write(
                    json.dumps(
                        {
                            "scenario": scenario["id"],
                            "step": step["number"],
                            "message": step["message"],
                            "check": check,
                            "result": result,
                            "status": "failed" if failure else "passed",
                            "failure": failure,
                        },
                        ensure_ascii=False,
                        default=str,
                    )
                    + "\n"
                )


def test_golden_checker_rejects_metric_loss_and_wrong_band_boundary(app):
    before = app.new_session()["plan"]
    actual = deepcopy(before)
    actual["metrics"] = before["metrics"][:-1]
    with pytest.raises(AssertionError):
        check_step(app, before, {"kind": "analysis", "plan": actual}, {"kind": "analysis"})
    actual = deepcopy(before)
    actual["groups"] = [
        {
            "field": "borrower_age",
            "kind": "bands",
            "bands": [{"lower": None, "upper": 21}, {"lower": 21, "upper": None}],
        }
    ]
    with pytest.raises(AssertionError):
        check_step(
            app,
            before,
            {"kind": "analysis", "plan": actual},
            {
                "kind": "analysis",
                "plan": {
                    "groups": [
                        {
                            "field": "borrower_age",
                            "kind": "bands",
                            "bands": [[None, 20], [20, None]],
                        }
                    ]
                },
            },
        )


def test_golden_checker_rejects_a_fabricated_sql_constant(app):
    before = app.new_session()["plan"]
    number = sql_expected(app, "active_customers")[0][0]
    result = {
        "kind": "sql",
        "plan": before,
        "data": {"sql": "SELECT " + str(number), "rows": [{"n": number}]},
    }
    with pytest.raises(AssertionError):
        check_step(
            app,
            before,
            result,
            {"kind": "sql", "numbers": "active_customers", "sql_contract": {"tables": ["monthly"]}},
        )
