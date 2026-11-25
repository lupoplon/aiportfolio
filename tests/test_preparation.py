"""Real source parts assemble the same facts as the established ZIP adapter."""

import csv
import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from portfolio.config import Catalog
from portfolio.data import Repository
from portfolio.demo import bundles
from portfolio.preparation import Preparation, assemble
from portfolio.web import create_app


def parts():
    raw = bundles(Catalog(), count=12)["2026-06-01"]
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        result = {k: z.read(k + ".csv") for k in ("applications", "loans", "monthly")}
    monthly = list(csv.DictReader(io.StringIO(result["monthly"].decode())))
    for row in monthly:
        row.pop("days_past_due")
    result["monthly"] = csv_bytes(monthly)
    result["overdue"] = b"customer_id,loan_id,overdue_start_date,overdue_end_date\n"
    return result


def csv_bytes(rows):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode()


def test_separate_sources_match_zip_and_preserve_optional_features(tmp_path):
    src = parts()
    apps = list(csv.DictReader(io.StringIO(src["applications"].decode())))
    src["features"] = csv_bytes(
        [{"application_id": apps[0]["application_id"], "new_factor": "", "other": "7"}]
    )
    src["bki"] = csv_bytes([{"application_id": apps[0]["application_id"], "score": "650"}])
    built = assemble(src, Catalog())
    assert built["report"]["status"] == "READY"
    assert built["report"]["joins"]["features"]["unmatched_applications"] > 0
    assert "features__new_factor" in built["report"]["unregistered_features"]
    mart = list(csv.DictReader(io.StringIO(built["mart"].decode())))
    assert len(mart) == 12
    assert "bki__score" in mart[0]
    a, b = Repository(tmp_path / "a.db", Catalog()), Repository(tmp_path / "b.db", Catalog())
    try:
        expected = io.BytesIO()
        with zipfile.ZipFile(expected, "w") as z:
            for kind in ("applications", "loans", "monthly"):
                content = src[kind]
                if kind == "monthly":
                    rows = list(csv.DictReader(io.StringIO(content.decode())))
                    content = csv_bytes([dict(r, days_past_due="0") for r in rows])
                z.writestr(kind + ".csv", content)
        assert a.upload(expected.getvalue())["digest"] == b.upload(built["bundle"])["digest"]
    finally:
        a.db.close()
        b.db.close()


def test_duplicates_conflicts_missing_links_and_columns():
    src = parts()
    loans = list(csv.DictReader(io.StringIO(src["loans"].decode())))
    same = src | {"loans": csv_bytes(loans + [loans[0]])}
    assert assemble(same, Catalog())["report"]["duplicates"]["loans"] == 1
    bad = dict(loans[0], original_principal_amount="999")
    cleaned = assemble(src | {"loans": csv_bytes(loans + [bad])}, Catalog())
    assert cleaned["report"]["counts"]["loans"] == len(loans) - 1
    assert any(i["reason"] == "DUPLICATE_CONFLICT" for i in cleaned["report"]["issues"])
    orphan = assemble(src | {"features": b"application_id,x\nmissing,1\n"}, Catalog())
    assert any(i["reason"] == "JOIN_MISSING" for i in orphan["report"]["issues"])
    with pytest.raises(ValueError, match="FIELD_ABSENT"):
        assemble(src | {"monthly": b"loan_id,snapshot_date\nL1,2026-06-30\n"}, Catalog())


def test_staging_isolated_immutable_and_restart_safe(app):
    prep = Preparation(app.repo)
    batch = prep.create("June")
    before = app.repo.metadata()
    for kind, content in parts().items():
        prep.stage(batch["id"], kind, content)
    assert app.repo.metadata() == before
    first = prep.build(batch["id"])
    assert first == prep.build(batch["id"])
    original = prep.bundle(first["id"])
    prep.stage(batch["id"], "loans", b"wrong\nvalue\n")
    with pytest.raises(ValueError, match="FIELD_ABSENT"):
        prep.build(batch["id"])
    assert prep.bundle(first["id"]) == original
    prep.stage(batch["id"], "loans", parts()["loans"])
    assert prep.build(batch["id"]) == first
    prep.stage(batch["id"], "features", b"application_id,new_field\n")
    newer = prep.build(batch["id"])
    assert newer["id"] != first["id"]
    restarted = Preparation(app.repo)
    assert restarted.bundle(first["id"]) == original
    assert app.repo.metadata() == before


def test_http_separate_upload_build_and_explicit_publish(app):
    before = app.repo.metadata()
    with TestClient(create_app(app)) as client:
        assert client.get("/prepare").status_code == 200
        assert client.post("/api/upload", content=b"not allowed").status_code == 404
        assert 'id="upload"' not in client.get("/").text
        batch = client.post("/api/preparation/batches", json={"name": "June"}).json()
        for kind, content in parts().items():
            response = client.put(
                f"/api/preparation/batches/{batch['id']}/sources/{kind}", content=content
            )
            assert response.status_code == 200, response.text
        built = client.post(f"/api/preparation/batches/{batch['id']}/build").json()
        assert built["report"]["status"] == "READY"
        assert app.repo.metadata() == before
        assert client.get(f"/api/preparation/builds/{built['id']}/mart.csv").status_code == 200
        assert client.post(f"/api/preparation/builds/{built['id']}/publish").status_code == 200
        assert app.repo.metadata()["counts"]["loans"] >= 12
        assert app.provider.payloads == []


def test_cli_and_service_build_identical_outputs(tmp_path):
    import subprocess
    import sys

    src = parts()
    args = []
    for kind, content in src.items():
        path = tmp_path / (kind + ".csv")
        path.write_bytes(content)
        args += ["--" + kind, str(path)]
    target = tmp_path / "result"
    result = subprocess.run(
        [sys.executable, "-m", "portfolio.preparation", *args, "--output", str(target)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    built = assemble(src, Catalog())
    assert not list(target.glob("*.zip"))
    for name, content in built["tables"].items():
        assert (target / name).read_bytes() == content
    assert (target / "mart.csv").read_bytes() == built["mart"]
    assert (target / "report.json").exists()


def test_optional_feature_enrichment_and_no_future_leakage():
    src = parts()
    apps = list(csv.DictReader(io.StringIO(src["applications"].decode())))
    loans = list(csv.DictReader(io.StringIO(src["loans"].decode())))
    for row in [*apps, *loans]:
        row["score"] = ""
    src["applications"], src["loans"] = csv_bytes(apps), csv_bytes(loans)
    key = apps[0]["application_id"]
    feature = {"application_id": key, "score": "789", "as_of": apps[0]["application_date"]}
    result = assemble(src | {"features": csv_bytes([feature])}, Catalog())
    with zipfile.ZipFile(io.BytesIO(result["bundle"])) as z:
        enriched = list(csv.DictReader(io.StringIO(z.read("loans.csv").decode())))
    assert next(r for r in enriched if r["application_id"] == key)["score"] == "789"
    future = assemble(src | {"features": csv_bytes([feature | {"as_of": "2099-01-01"}])}, Catalog())
    assert any(i["reason"] == "FUTURE_FEATURE" for i in future["report"]["issues"])
    conflict = assemble(src | {"features": csv_bytes([feature, feature | {"score": "700"}])}, Catalog())
    assert any(i["reason"] == "DUPLICATE_CONFLICT" and i["action"] == "NULL"
               for i in conflict["report"]["issues"])
    missing = dict(apps[0])
    missing.pop("application_date")
    with pytest.raises(ValueError, match="FIELD_ABSENT"):
        assemble(src | {"applications": csv_bytes([missing])}, Catalog())


def test_persistent_sources_and_shared_build_reference(tmp_path):
    path = tmp_path / "prep.sqlite"
    repo = Repository(path, Catalog())
    prep = Preparation(repo)
    first, second = prep.create("first"), prep.create("second")
    for bid in (first["id"], second["id"]):
        for kind, content in parts().items():
            prep.stage(bid, kind, content)
    built = prep.build(first["id"])
    assert prep.build(second["id"]) == built
    assert prep.batch(second["id"])["builds"][0] == built
    original = prep.bundle(built["id"])
    repo.db.close()
    reopened = Repository(path, Catalog())
    try:
        restored = Preparation(reopened)
        assert restored.batch(first["id"])["builds"][0] == built
        assert restored.bundle(built["id"]) == original
        restored.remove(first["id"], "monthly")
        with pytest.raises(ValueError, match="FIELD_ABSENT"):
            restored.build(first["id"])
        assert restored.bundle(built["id"]) == original
        assert reopened.metadata() == {}
    finally:
        reopened.db.close()


def test_schema_changes_nulls_and_failed_build_do_not_change_previous(app):
    prep = app.preparation
    batch = prep.create("feature versions")
    src = parts()
    for kind, content in src.items():
        prep.stage(batch["id"], kind, content)
    apps = list(csv.DictReader(io.StringIO(src["applications"].decode())))
    key = apps[0]["application_id"]
    prep.stage(batch["id"], "features", csv_bytes([{"application_id": key, "factor": ""}]))
    first = prep.build(batch["id"])
    original = prep.output(first["id"], "mart")
    assert "features__factor" in first["report"]["unregistered_features"]
    prep.stage(batch["id"], "features", b"application_id,replacement\n")
    second = prep.build(batch["id"])
    assert "features__factor" not in second["report"]["unregistered_features"]
    assert "features__replacement" in second["report"]["unregistered_features"]
    assert prep.output(first["id"], "mart") == original
    live = app.repo.metadata()
    monthly = list(csv.DictReader(io.StringIO(src["monthly"].decode())))
    monthly[0]["loan_id"] = "unknown"
    prep.stage(batch["id"], "monthly", csv_bytes(monthly))
    partial = prep.build(batch["id"])
    assert partial["report"]["quality"]["status"] == "PARTIAL"
    assert app.repo.metadata() == live
    assert prep.output(first["id"], "mart") == original


def test_publish_rejects_catalog_drift(app):
    batch = app.preparation.create("pinned catalog")
    for kind, content in parts().items():
        app.preparation.stage(batch["id"], kind, content)
    built = app.preparation.build(batch["id"])
    before = app.repo.metadata()
    app.repo.catalog.data["version"] = "changed-after-build"
    with TestClient(create_app(app)) as client:
        response = client.post(f"/api/preparation/builds/{built['id']}/publish")
        assert response.status_code == 400
        assert "Каталог изменился" in response.json()["detail"]
    assert app.repo.metadata() == before
    assert app.preparation.bundle(built["id"])
