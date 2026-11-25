"""Automatic interval names and one feature set at public boundaries."""

import pytest
from fastapi.testclient import TestClient
from portfolio.web import create_app
from portfolio.contracts import Band, Group
from portfolio.columns import ColumnSetting, profile, catalog_for_columns


@pytest.mark.parametrize(
    "lower,upper,label",
    [
        (1, 2, "[1-2)"),
        (1.0, 2.5, "[1-2.5)"),
        ("2026-08-01", "2026-09-01", "[2026-08 - 2026-09)"),
        (None, 2, "(-∞-2)"),
        (1, None, "[1-+∞)"),
    ],
)
def test_empty_band_labels_are_generated(lower, upper, label):
    assert Band(label="  ", lower=lower, upper=upper).label == label
    assert Band(lower=lower, upper=upper).label == label
    assert Band(label="Моя группа", lower=lower, upper=upper).label == "Моя группа"


def test_unnamed_groups_work_in_analysis_and_definition_drafts(app):
    group = {
        "field": "score",
        "kind": "bands",
        "bands": [{"label": "", "lower": 500, "upper": 600}, {"lower": 600, "upper": 700}],
    }
    with TestClient(create_app(app)) as client:
        sid = client.post("/api/sessions").json()["id"]
        result = client.post(
            "/api/analyze",
            json={
                "session_id": sid,
                "plan": {"view": "segments", "metrics": ["issued_loan_count"], "groups": [group]},
            },
        )
        assert result.status_code == 200, result.text
        assert [
            b["label"]
            for b in client.get("/api/sessions/" + sid).json()["plan"]["groups"][0]["bands"]
        ] == ["[500-600)", "[600-700)"]
        draft = client.post(
            "/api/definitions/drafts",
            json={"kind": "partition", "name": "score_auto", "title": "Скор", "group": group},
        )
        assert draft.status_code == 200, draft.text
    with pytest.raises(ValueError, match="пересекаются"):
        Group(field="score", kind="bands", bands=[Band(lower=1, upper=3), Band(lower=2, upper=4)])


def test_one_feature_switch_enables_slicing_and_discovery(app):
    setting = ColumnSetting(
        source="applications", field="custom_feature", dtype="TEXT", analytical_enabled=True
    )
    assert setting.discovery_enabled is True
    columns = profile(
        {"applications": (["custom_feature"], [{"custom_feature": "A"}])},
        app.repo.catalog,
        [setting.model_dump()],
    )
    catalog = catalog_for_columns(app.repo.catalog, columns)
    assert "custom_feature" in catalog.data["dimensions"]
    assert catalog.tables["loans"]["fields"]["custom_feature"]["discovery_enabled"] is True
    setting.analytical_enabled = False
    catalog = catalog_for_columns(
        app.repo.catalog,
        profile(
            {"applications": (["custom_feature"], [{"custom_feature": "A"}])},
            app.repo.catalog,
            [setting.model_dump()],
        ),
    )
    assert "custom_feature" not in catalog.data["dimensions"]
