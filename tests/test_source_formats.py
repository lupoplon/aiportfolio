"""Real files follow the existing HTTP staging/build/publication boundary."""

import io
import csv
from datetime import datetime
from decimal import Decimal
import pytest
from fastapi.testclient import TestClient
import openpyxl
import pyarrow as pa
import pyarrow.parquet as pq
from portfolio.web import create_app
from test_preparation import parts


def encoded(raw, fmt):
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    out = io.BytesIO()
    if fmt == "xlsx":
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "Данные"
        for row in rows:
            sheet.append(row)
        book.save(out)
    else:
        pq.write_table(
            pa.Table.from_pylist([dict(zip(rows[0], row)) for row in rows[1:]])
            if len(rows) > 1
            else pa.table({name: pa.array([], type=pa.string()) for name in rows[0]}),
            out,
        )
    return out.getvalue()


@pytest.mark.parametrize("fmt", ["xlsx", "parquet"])
def test_binary_files_reach_same_published_metrics(app, fmt):
    before = app.repo.metadata()["counts"]
    with TestClient(create_app(app)) as client:
        bid = client.post("/api/preparation/batches", json={"name": fmt}).json()["id"]
        for kind, raw in parts().items():
            response = client.put(
                f"/api/preparation/batches/{bid}/sources/{kind}?format={fmt}",
                content=encoded(raw, fmt),
            )
            assert response.status_code == 200, response.text
            assert response.json()["format"] == fmt
        build = client.post(f"/api/preparation/batches/{bid}/build")
        assert build.status_code == 200, build.text
        published = client.post("/api/preparation/builds/" + build.json()["id"] + "/publish")
        assert published.status_code == 200, published.text
        assert published.json()["counts"]["loans"] == 12
        assert before["loans"] > 12
        session = client.post("/api/sessions").json()["id"]
        response = client.post(
            "/api/analyze",
            json={
                "session_id": session,
                "plan": {
                    "view": "segments",
                    "metrics": [
                        "application_count",
                        "approval_rate",
                        "issued_loan_count",
                        "issued_amount",
                    ],
                },
            },
        )
        assert response.status_code == 200, response.text
        row = response.json()["analysis"]["rows"][0]
        applications = list(csv.DictReader(io.StringIO(parts()["applications"].decode())))
        loans = list(csv.DictReader(io.StringIO(parts()["loans"].decode())))
        assert row["application_count"] == len(applications)
        assert row["issued_loan_count"] == len(loans)
        assert row["issued_amount"] == float(
            sum(Decimal(loan["original_principal_amount"]) for loan in loans)
        )
        assert row["approval_rate"] == pytest.approx(
            sum(int(item["decision"]) > 0 for item in applications) / len(applications)
        )


def test_excel_requires_sheet_selection_and_keeps_dates_and_nulls(app):
    book = openpyxl.Workbook()
    book.active.title = "Первый"
    book.create_sheet("Второй")
    book["Второй"].append(["application_id", "application_date", "decision", "optional"])
    book["Второй"].append(["001", datetime(2026, 6, 1), 2, None])
    out = io.BytesIO()
    book.save(out)
    raw = out.getvalue()
    with TestClient(create_app(app)) as client:
        bid = client.post("/api/preparation/batches", json={"name": "sheets"}).json()["id"]
        assert client.post("/api/preparation/workbook-sheets", content=raw).json()["sheets"] == [
            "Первый",
            "Второй",
        ]
        url = f"/api/preparation/batches/{bid}/sources/applications?format=xlsx"
        assert client.put(url, content=raw).status_code == 400
        response = client.put(url + "&sheet=Второй", content=raw)
        assert response.status_code == 200, response.text
        source = (
            app.repo.db.execute(
                "SELECT content FROM prep_sources WHERE id=?", (response.json()["id"],)
            )
            .fetchone()[0]
            .decode()
        )
        assert "001,2026-06-01,2," in source
        assert client.put(url + "&sheet=missing", content=raw).status_code == 400


def test_invalid_format_does_not_change_source(app):
    with TestClient(create_app(app)) as client:
        bid = client.post("/api/preparation/batches", json={"name": "bad"}).json()["id"]
        for fmt in ("xlsx", "parquet", "exe"):
            response = client.put(
                f"/api/preparation/batches/{bid}/sources/applications?format={fmt}",
                content=b"broken",
            )
            assert response.status_code == 400, response.text
        assert client.get("/api/preparation/batches/" + bid).json()["sources"] == {}
