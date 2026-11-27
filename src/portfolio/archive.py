"""Immutable content-addressed snapshots, analysis artifacts and segment versions."""

from __future__ import annotations

import json

from .config import Catalog
from .engine import Engine
from .identity import canonical as canonical
from .identity import digest as digest


class FrozenRepository:
    def __init__(self, value):
        self.catalog = Catalog(data=value["catalog"])
        self.value = value

    def records(self, role):
        return self.value["sources"][role]

    def metadata(self):
        return self.value["metadata"]


class Archive:
    def __init__(self, repo):
        self.repo = repo
        self._cache = {}
        repo.db.executescript("""
            CREATE TABLE IF NOT EXISTS portfolio_snapshots(id TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS snapshot_events(id TEXT PRIMARY KEY, processed INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS analysis_artifacts(id TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS segment_versions(name TEXT, version INTEGER, value TEXT NOT NULL, PRIMARY KEY(name,version));
        """)
        for table in ("portfolio_snapshots", "analysis_artifacts", "segment_versions"):
            for op in ("UPDATE", "DELETE"):
                repo.db.execute(
                    f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{op} BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT, 'immutable analytical entity'); END"
                )
        repo.db.commit()

    def capture(self, metadata):
        value = {
            "metadata": metadata,
            "catalog": self.repo.catalog.data,
            "sources": {
                role: sorted(self.repo.records(role), key=canonical)
                for role in self.repo.catalog.tables
            },
        }
        sid = digest(value)
        self.repo.db.execute(
            "INSERT OR IGNORE INTO portfolio_snapshots VALUES(?,?)", (sid, canonical(value))
        )
        self.repo.db.execute(
            "INSERT OR REPLACE INTO meta VALUES('snapshot_id',?)", (canonical(sid),)
        )
        self.repo.db.execute("INSERT OR IGNORE INTO snapshot_events(id) VALUES(?)", (sid,))
        return sid

    def latest(self):
        sid = self.repo.metadata().get("snapshot_id")
        if not sid:
            raise ValueError("Сначала загрузите данные")
        return sid

    def current(self):
        sid = self.latest()
        stored = self.snapshot(sid)
        sources = {
            role: sorted(self.repo.records(role), key=canonical)
            for role in self.repo.catalog.tables
        }
        if sources != stored["sources"] or self.repo.catalog.data != stored["catalog"]:
            meta = {k: v for k, v in self.repo.metadata().items() if k != "snapshot_id"}
            meta["digest"] = digest(sources)
            meta["revision"] += 1
            for key, value in meta.items():
                self.repo.db.execute(
                    "INSERT OR REPLACE INTO meta VALUES(?,?)", (key, canonical(value))
                )
            sid = self.capture(meta)
            self.repo.db.commit()
        return sid

    def snapshot(self, sid=None):
        sid = sid or self.latest()
        if sid in self._cache:
            return self._cache[sid]
        row = self.repo.db.execute(
            "SELECT value FROM portfolio_snapshots WHERE id=?", (sid or self.latest(),)
        ).fetchone()
        if not row:
            raise ValueError("Snapshot не найден")
        value = json.loads(row[0])
        if len(self._cache) >= 4:
            self._cache.pop(next(iter(self._cache)))
        self._cache[sid] = value
        return value

    def engine(self, sid=None):
        return Engine(FrozenRepository(self.snapshot(sid)), immutable=True)

    def persist(self, plan, sid, result):
        def strings(value):
            if isinstance(value, dict):
                return {s for v in value.values() for s in strings(v)}
            if isinstance(value, list):
                return {s for v in value for s in strings(v)}
            return {value.split("@")[0]} if isinstance(value, str) else set()

        refs = strings(plan) | strings(result.get("metric"))
        versions = {
            k: v["version"]
            for k, v in self.snapshot(sid)["catalog"]["metrics"].items()
            if k in refs
        }
        for row in result.get("rows", []):
            if "_sample" in row:
                row["sample_n"] = row["_sample"]
        envelope = dict(
            result,
            snapshot_id=sid,
            as_of=self.snapshot(sid)["metadata"]["coverage"],
            plan_hash=digest(plan),
            metric_versions=versions,
            provenance={"plan": plan, "snapshot_id": sid, "metric_versions": versions},
        )
        quality = self.snapshot(sid)["metadata"].get("quality")
        if quality is not None:
            envelope["quality"] = quality
            if quality.get("status") == "PARTIAL":
                envelope["warnings"] = [*envelope.get("warnings", []), "CLEANED_POPULATION_PARTIAL"]
        aid = digest(envelope)
        envelope["analysis_id"] = aid
        encoded = canonical(envelope)
        self.repo.db.execute("INSERT OR IGNORE INTO analysis_artifacts VALUES(?,?)", (aid, encoded))
        self.repo.db.commit()
        return envelope

    def artifact(self, aid):
        row = self.repo.db.execute(
            "SELECT value FROM analysis_artifacts WHERE id=?", (aid,)
        ).fetchone()
        if not row:
            raise ValueError("Анализ не найден")
        return json.loads(row[0])

    def save_segment(self, name, expression, source_analysis_id):
        if not name.strip() or len(name) > 100:
            raise ValueError("Нужно имя сегмента (до 100 символов)")
        version = self.repo.db.execute(
            "SELECT COALESCE(MAX(version),0)+1 FROM segment_versions WHERE name=?", (name,)
        ).fetchone()[0]
        value = {
            "id": name,
            "version": version,
            "expression": expression,
            "source_analysis_id": source_analysis_id,
        }
        self.repo.db.execute(
            "INSERT INTO segment_versions VALUES(?,?,?)", (name, version, canonical(value))
        )
        self.repo.db.commit()
        return value

    def segments(self):
        return [
            json.loads(r[0])
            for r in self.repo.db.execute(
                "SELECT value FROM segment_versions ORDER BY name,version"
            )
        ]

    def segment(self, name, version):
        row = self.repo.db.execute(
            "SELECT value FROM segment_versions WHERE name=? AND version=?", (name, version)
        ).fetchone()
        if not row:
            raise ValueError("Сегмент не найден")
        return json.loads(row[0])


class SnapshotEngine(Engine):
    def __init__(self, repo, archive):
        super().__init__(repo)
        self.archive = archive

    def run(self, plan):
        sid = plan.snapshot_id or self.archive.current()
        pinned = plan.model_copy(update={"snapshot_id": sid})
        if plan.snapshot_id:
            engine = self.archive.engine(sid)
            result = engine.run(pinned)
            for key in ("loans", "history", "coverage", "null_labels", "residual_labels"):
                if hasattr(engine, key):
                    setattr(self, key, getattr(engine, key))
        else:
            result = super().run(pinned)
        return self.archive.persist(pinned.model_dump(), sid, result)
