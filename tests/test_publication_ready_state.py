"""Cached builds must pin the exact selected column version."""

import json
from portfolio.identity import digest
from test_unified_applications import unified_sources


def test_rebuild_after_column_version_change_can_be_published(app):
    prep = app.preparation
    bid = prep.create("ready")["id"]
    for kind, content in unified_sources().items():
        prep.stage(bid, kind, content)
    prep.configure_columns(bid, {"columns": []})
    # Reproduce a persisted pre-unification setting: the legacy search flag
    # differs, while the current normalized catalog is semantically identical.
    saved = app.repo.db.execute(
        "SELECT v.value FROM prep_column_versions v JOIN prep_column_slots s ON s.version_id=v.id WHERE s.batch_id=?",
        (bid,),
    ).fetchone()[0]
    legacy = json.loads(saved)
    for item in legacy:
        item["discovery_enabled"] = False
    old_version = digest(legacy)
    app.repo.db.execute(
        "INSERT OR IGNORE INTO prep_column_versions VALUES(?,?)", (old_version, json.dumps(legacy))
    )
    app.repo.db.execute(
        "UPDATE prep_column_slots SET version_id=? WHERE batch_id=?", (old_version, bid)
    )
    app.repo.db.commit()
    old = prep.build(bid)
    assert old["report"]["column_config_version"] == old_version
    current = prep.configure_columns(bid, {"columns": []})
    assert current["version"] != old_version
    new = prep.build(bid)
    assert new["report"]["column_config_version"] == prep.batch(bid)["column_version"]
    assert new["id"] != old["id"]
    result = app.publish_preparation(new["id"])
    assert result["quality"]["build_id"] == new["id"]
    assert prep.build(bid)["id"] == new["id"]


def test_inherited_column_version_matches_normalized_profile_and_build(app):
    from copy import deepcopy
    from portfolio.config import Catalog

    data = deepcopy(app.repo.catalog.data)
    data["tables"]["applications"]["fields"]["decision"]["name"] = "DECISION"
    data["column_settings"] = [
        {
            "source": "applications",
            "field": "DECISION",
            "role": "decision",
            "dtype": "INTEGER",
            "analytical_enabled": False,
            "discovery_enabled": False,
            "title": "Решение",
            "unit": None,
        }
    ]
    app.repo.catalog = Catalog(data=data)
    prep = app.preparation
    bid = prep.create("inherited")["id"]
    for kind, content in unified_sources().items():
        prep.stage(bid, kind, content)
    assert prep.batch(bid)["column_version"] == prep.columns(bid)["version"]
    build = prep.build(bid)
    assert build["report"]["column_config_version"] == prep.batch(bid)["column_version"]


def test_customer_fields_are_available_in_first_build(app):
    from portfolio.columns import _CUSTOMER_ANALYSIS_FIELDS

    prep = app.preparation
    batch = prep.create("customer format")["id"]
    sources = unified_sources()
    fields = [*sorted(_CUSTOMER_ANALYSIS_FIELDS), "Флаг КП", "Длит-ть на 01.07.26"]
    header, *rows = sources["applications"].decode().splitlines()
    values = ["0.012" if field == "модельный pd" else "Example" for field in fields]
    sources["applications"] = (
        header + "," + ",".join(fields) + "\n"
        + "\n".join(row + "," + ",".join(values) for row in rows) + "\n"
    ).encode()
    for kind, raw in sources.items():
        prep.stage(batch, kind, raw)

    profile = {c["field"]: c for c in prep.columns(batch)["columns"]
               if c["source"] == "applications"}
    assert profile["модельный pd"]["analytical_enabled"]
    assert profile["Кредитный рейтинг"]["analytical_enabled"]
    assert not profile["Флаг КП"]["analytical_enabled"]
    assert not profile["Длит-ть на 01.07.26"]["analytical_enabled"]

    build = prep.build(batch)
    assert profile["модельный pd"]["logical_name"] in build["report"]["catalog"]["dimensions"]
    assert profile["Флаг КП"]["logical_name"] not in build["report"]["catalog"]["dimensions"]
    app.publish_preparation(build["id"])

    field = profile["модельный pd"]
    setting = {key: field[key] for key in (
        "source", "field", "dtype", "title", "unit", "role",
    )}
    prep.configure_columns(batch, {"columns": [dict(setting, analytical_enabled=False)]})
    assert profile["модельный pd"]["logical_name"] not in (
        prep.build(batch)["report"]["catalog"]["dimensions"]
    )
