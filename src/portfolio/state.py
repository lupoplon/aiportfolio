"""Small SQLite-backed definition and turn-state adapters; no graph runtime."""

import json
from dataclasses import dataclass
from types import SimpleNamespace


@dataclass
class Definition:
    value: dict


class AnalyticalStore:
    def __init__(self, repo):
        self.repo = repo

    def _kind(self, namespace):
        if tuple(namespace) not in {("portfolio", "monitor"), ("portfolio", "rule")}:
            raise ValueError("Недопустимая область аналитических объектов")
        return namespace[1]

    def get(self, namespace, key):
        found = [x for x in self.repo.objects(self._kind(namespace)) if x["name"] == key]
        return Definition(found[0]["value"]) if found else None

    def put(self, namespace, key, value):
        kind = self._kind(namespace)
        if value is None:
            self.repo.delete(kind, key)
        else:
            self.repo.save(kind, key, value)


class TurnJournal:
    """Compatibility inspection view. Accepted plans/history remain in sessions."""

    def __init__(self, connection):
        self.db = connection
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS turn_state(session_id TEXT PRIMARY KEY, value TEXT)"
        )
        self.db.commit()

    def record(self, sid, state):
        self.db.execute("INSERT OR REPLACE INTO turn_state VALUES(?,?)", (sid, json.dumps(state)))
        self.db.commit()

    def get_state(self, config):
        row = self.db.execute(
            "SELECT value FROM turn_state WHERE session_id=?",
            (config["configurable"]["thread_id"],),
        ).fetchone()
        return SimpleNamespace(values=json.loads(row[0]) if row else {})

    def delete_thread(self, sid):
        self.db.execute("DELETE FROM turn_state WHERE session_id=?", (sid,))
        # Clean pre-adoption checkpoint rows without interpreting serialized content.
        for table in ("checkpoints", "writes"):
            exists = self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            if exists:
                self.db.execute(f'DELETE FROM "{table}" WHERE thread_id=?', (sid,))
        self.db.commit()
