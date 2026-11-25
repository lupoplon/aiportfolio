"""Republishing the current build must not reimport the portfolio."""

from unittest.mock import patch
from test_preparation import parts


def test_current_build_republication_skips_import_and_preserves_snapshot(app):
    batch = app.preparation.create("repeat")
    for kind, raw in parts().items():
        app.preparation.stage(batch["id"], kind, raw)
    build = app.preparation.build(batch["id"])
    first = app.publish_preparation(build["id"])
    with patch.object(app.repo, "upload", side_effect=AssertionError("Repeated full import")):
        second = app.publish_preparation(build["id"])
    assert first["snapshot_id"] == second["snapshot_id"]
    assert first["digest"] == second["digest"]
    assert first["revision"] == second["revision"]


def test_old_build_is_not_skipped_after_a_different_publication(app):
    batch = app.preparation.create("old")
    for kind, raw in parts().items():
        app.preparation.stage(batch["id"], kind, raw)
    old = app.preparation.build(batch["id"])
    app.publish_preparation(old["id"])
    from portfolio.demo import bundles

    app.upload(bundles(app.repo.catalog, count=24)["2026-06-01"])
    with patch.object(app.repo, "upload", wraps=app.repo.upload) as upload:
        app.publish_preparation(old["id"])
        assert upload.call_count == 1
    assert app.repo.metadata()["counts"]["loans"] == 12
