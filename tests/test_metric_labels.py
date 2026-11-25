from copy import deepcopy
from portfolio.config import Catalog


def test_legacy_labels_are_presented_as_amount_without_mutating_catalog():
    data = deepcopy(Catalog().data)
    metric = next(
        key
        for key, spec in data["metrics"].items()
        if spec["op"] == "bad_amount" and spec["family"] == "point"
    )
    data["metrics"][metric].update(
        title="NPL30+@2 · плохой остаток", selection_label="NPL30+@2 · плохой остаток"
    )
    catalog = Catalog(data=data)
    assert catalog.metric_title(metric) == "NPL30+@2 · сумма"
    assert catalog.public()["metrics"][metric]["selection_label"] == "NPL30+@2 · сумма"
    assert catalog.metrics[metric]["title"] == "NPL30+@2 · плохой остаток"


def test_current_metric_labels_do_not_use_bad_balance():
    for spec in Catalog().public()["metrics"].values():
        for key in ("title", "selection_label", "description"):
            assert "плохой остаток" not in spec.get(key, "").lower()


def test_configurator_uses_display_labels_for_persisted_catalog(app):
    from fastapi.testclient import TestClient
    from portfolio.web import create_app

    metric = next(
        key for key, spec in app.repo.catalog.metrics.items() if spec["op"] == "bad_amount"
    )
    app.repo.catalog.metrics[metric]["title"] = "DPD30+ · плохой остаток"
    with TestClient(create_app(app)) as client:
        title = client.get("/api/definitions").json()["templates"][metric]["title"]
        assert title == "DPD30+ · сумма"
    assert app.repo.catalog.metrics[metric]["title"] == "DPD30+ · плохой остаток"
