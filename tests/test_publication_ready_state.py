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
