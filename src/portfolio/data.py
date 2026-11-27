"""Validated, atomic incremental uploads and persistence of analytical definitions."""

from __future__ import annotations

import calendar
import csv
import hashlib
import io
import json
import math
import sqlite3
import threading
import zipfile
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .config import Catalog, quote
from .periods import add_month as add_month
from .periods import mob as mob
from .periods import month as month


class Repository:
    """One local workspace. No personal facts or permanent calculation archive."""

    def __init__(self, path: str | Path, catalog: Catalog):
        self.catalog = catalog
        self.path = str(path)
        self.lock = threading.RLock()
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("CREATE TABLE IF NOT EXISTS workspace_catalog(id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
        published = self.db.execute("SELECT value FROM workspace_catalog WHERE id=1").fetchone()
        if published:
            self.catalog = Catalog(data=json.loads(published[0]))
            forecast = catalog.metrics.get("npl30_4mob_account_forecast")
            if forecast:
                self.catalog.metrics.setdefault("npl30_4mob_account_forecast", forecast)
        catalog = self.catalog
        self._ensure_fact_schema(catalog)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS definitions(
                kind TEXT NOT NULL,name TEXT NOT NULL,version INTEGER NOT NULL,
                value TEXT NOT NULL,PRIMARY KEY(kind,name));
        """)
        for column in ["created_at", "updated_at"]:
            if column not in {r[1] for r in self.db.execute("PRAGMA table_info(definitions)")}:
                self.db.execute(f"ALTER TABLE definitions ADD COLUMN {column} TEXT")
        self.db.commit()
        from .archive import Archive

        self.archive = Archive(self)
        if self.metadata().get("coverage") and not self.metadata().get("snapshot_id"):
            self.archive.capture(self.metadata())
            self.db.commit()

    def _ensure_fact_schema(self, catalog):
        for role, table in catalog.tables.items():
            cols = []
            for field in table["fields"].values():
                sqltype = (
                    "INTEGER"
                    if field["type"] in {"INTEGER", "MONEY"}
                    else ("REAL" if field["type"] == "REAL" else "TEXT")
                )
                cols.append(
                    quote(field["name"])
                    + " "
                    + sqltype
                    + (" NOT NULL" if field["required"] else "")
                )
            keys = ",".join(quote(catalog.col(k, role)) for k in table["key"])
            self.db.execute(
                f"CREATE TABLE IF NOT EXISTS {quote(table['name'])}"
                f"({','.join(cols)}, PRIMARY KEY({keys}))"
            )
        # New nullable attributes extend existing facts without inventing values.
        for table in catalog.tables.values():
            existing = {r[1] for r in self.db.execute(f"PRAGMA table_info({quote(table['name'])})")}
            for field in table["fields"].values():
                if field["name"] in existing:
                    continue
                if field["required"]:
                    raise ValueError("Новое обязательное поле требует явной миграции или новой БД")
                kind = field["type"]
                sqltype = (
                    "INTEGER"
                    if kind in {"INTEGER", "MONEY"}
                    else "REAL"
                    if kind == "REAL"
                    else "TEXT"
                )
                self.db.execute(
                    f"ALTER TABLE {quote(table['name'])} ADD COLUMN {quote(field['name'])} {sqltype}"
                )

    def records(self, role: str) -> list[dict]:
        return [
            dict(r) for r in self.db.execute("SELECT * FROM " + quote(self.catalog.table(role)))
        ]

    def metadata(self) -> dict:
        return {
            row["key"]: json.loads(row["value"]) for row in self.db.execute("SELECT * FROM meta")
        }

    def objects(self, kind: str) -> list[dict]:
        return [
            dict(row) | {"value": json.loads(row["value"])}
            for row in self.db.execute(
                "SELECT * FROM definitions WHERE kind=? ORDER BY name", (kind,)
            )
        ]

    def get(self, kind: str, name: str) -> dict:
        items = [item for item in self.objects(kind) if item["name"] == name]
        if not items:
            raise ValueError("Сохранённое определение не найдено")
        return items[0]

    def save(self, kind: str, name: str, value: dict) -> dict:
        if not name.strip():
            raise ValueError("Нужно имя определения")
        old = [x for x in self.objects(kind) if x["name"] == name]
        version = old[0]["version"] + 1 if old else 1
        now = datetime.now(UTC).isoformat()
        created = old[0].get("created_at") if old else now
        self.db.execute(
            "INSERT OR REPLACE INTO definitions(kind,name,version,value,created_at,updated_at) VALUES(?,?,?,?,?,?)",
            (kind, name, version, json.dumps(value, ensure_ascii=False), created or now, now),
        )
        self.db.commit()
        return self.get(kind, name)

    def delete(self, kind: str, name: str):
        self.get(kind, name)
        self.db.execute("DELETE FROM definitions WHERE kind=? AND name=?", (kind, name))
        self.db.commit()

    def read_bundle(self, content: bytes, *, catalog=None) -> dict[str, list[dict]]:
        c = catalog or self.catalog
        limits = c.data["limits"]
        if len(content) > limits["max_upload_bytes"]:
            raise ValueError("Слишком большой архив")
        result = {}
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            names = archive.namelist()
            expected = {c.table(role) + ".csv": role for role in c.tables}
            if len(names) != len(set(names)) or set(names) - set(expected):
                raise ValueError("ZIP содержит неизвестные файлы или повторяющиеся имена")
            if (
                not names
                or sum(i.file_size for i in archive.infolist()) > limits["max_archive_bytes"]
            ):
                raise ValueError("Пустой или слишком большой архив")
            for name in names:
                role = expected[name]
                reader = csv.DictReader(io.StringIO(archive.read(name).decode("utf-8-sig")))
                spec = c.tables[role]["fields"]
                allowed = {v["name"] for v in spec.values()}
                required = {v["name"] for v in spec.values() if v["required"]}
                headers = reader.fieldnames or []
                if (
                    len(headers) != len(set(headers))
                    or not required <= set(headers)
                    or set(headers) - allowed
                ):
                    raise ValueError(f"Неверные заголовки {name}; нужны {sorted(required)}")
                rows, seen = [], set()
                for row in reader:
                    if len(rows) >= limits["max_source_rows"]:
                        raise ValueError("Слишком много строк")
                    if None in row:
                        raise ValueError("Число значений в строке не соответствует заголовку")
                    typed = self._typed(role, row, catalog=c)
                    key = tuple(
                        typed[c.col(k, role)] for k in c.tables[role]["key"]
                    )
                    if key in seen:
                        raise ValueError(f"Повтор ключа в {name}: {key}")
                    seen.add(key)
                    rows.append(typed)
                result[role] = rows
        return result

    def _typed(self, role: str, row: dict, *, catalog=None) -> dict:
        result = {}
        c = catalog or self.catalog
        for spec in c.tables[role]["fields"].values():
            name, kind = spec["name"], spec["type"]
            raw = row.get(name)
            value = None if raw is None or not str(raw).strip() else str(raw).strip()
            if value is None:
                if spec["required"]:
                    raise ValueError(f"Обязательное поле {name} пусто")
            elif kind == "DATE":
                value = date.fromisoformat(value).isoformat()
            elif kind in {"MONEY", "REAL", "INTEGER"}:
                try:
                    number = Decimal(value)
                    if not number.is_finite():
                        raise ValueError("Число не конечно")
                    if kind == "MONEY":
                        if number < 0 or number.as_tuple().exponent < -2:
                            raise ValueError(
                                "Сумма должна быть неотрицательной с точностью до копейки"
                            )
                        value = int(number * 100)
                        if value > 2**63 - 1:
                            raise ValueError("Сумма превышает допустимую точность хранения")
                    elif kind == "INTEGER":
                        if number != number.to_integral_value():
                            raise ValueError("Нужно целое число")
                        value = int(number)
                    else:
                        value = float(number)
                        if not math.isfinite(value):
                            raise ValueError("Число не конечно")
                except InvalidOperation as exc:
                    raise ValueError(f"Не число: {name}") from exc
            result[name] = value
        return result

    def upload(
        self, content: bytes, *, quality: dict | None = None, replace: bool = False,
        catalog: Catalog | None = None
    ) -> dict:
        """Patch by business keys; validate complete merged history before commit."""
        desired = catalog or self.catalog
        if catalog is not None and not replace:
            raise ValueError("Изменение каталога требует публикации полного снимка")
        bundle = self.read_bundle(content, catalog=desired)
        if replace and set(bundle) != set(desired.tables):
            raise ValueError("Для замены снимка нужны все основные таблицы")
        with self.lock:
            before = self.metadata()
            original_catalog = self.catalog
            try:
                self.db.execute("BEGIN")
                if desired.tables != original_catalog.tables:
                    for table in reversed(list(original_catalog.tables.values())):
                        self.db.execute("DROP TABLE " + quote(table["name"]))
                    self._ensure_fact_schema(desired)
                self.catalog = desired
                if replace:
                    for role in reversed(list(self.catalog.tables)):
                        self.db.execute("DELETE FROM " + quote(self.catalog.table(role)))
                for role, rows in bundle.items():
                    names = [v["name"] for v in self.catalog.tables[role]["fields"].values()]
                    sql = (
                        f"INSERT OR REPLACE INTO {quote(self.catalog.table(role))}"
                        f"({','.join(map(quote, names))}) VALUES({','.join('?' for _ in names)})"
                    )
                    self.db.executemany(sql, [tuple(row[n] for n in names) for row in rows])
                self._validate_history(quality)
                snapshots = self.records("monthly")
                coverage = (quality or {}).get("expected_coverage") or max(
                    r[self.catalog.col("snapshot_date", "monthly")] for r in snapshots
                )
                digest = hashlib.sha256(
                    json.dumps(
                        {
                            role: sorted(
                                self.records(role), key=lambda r: json.dumps(r, sort_keys=True)
                            )
                            for role in self.catalog.tables
                        },
                        sort_keys=True,
                    ).encode()
                ).hexdigest()
                if quality is not None:
                    digest = hashlib.sha256(
                        json.dumps({"facts": digest, "quality": quality}, sort_keys=True).encode()
                    ).hexdigest()
                revision = before.get("revision", 0) + (digest != before.get("digest"))
                meta = {
                    "coverage": coverage,
                    "digest": digest,
                    "revision": revision,
                    "mapping": self.catalog.data["version"],
                    "counts": {r: len(self.records(r)) for r in self.catalog.tables},
                }
                if quality is not None:
                    meta["quality"] = quality
                else:
                    self.db.execute("DELETE FROM meta WHERE key='quality'")
                for key, value in meta.items():
                    self.db.execute(
                        "INSERT OR REPLACE INTO meta VALUES(?,?)", (key, json.dumps(value))
                    )
                if catalog is not None:
                    self.db.execute("INSERT OR REPLACE INTO workspace_catalog VALUES(1,?)",
                                    (json.dumps(desired.data, ensure_ascii=False),))
                meta["snapshot_id"] = self.archive.capture(meta)
                self.db.commit()
                return meta
            except Exception:
                self.db.rollback()
                self.catalog = original_catalog
                raise

    def _validate_history(self, quality=None):
        c = self.catalog
        excluded = {
            (item["loan_id"], month(item["observation_date"]))
            for item in (quality or {}).get("excluded_observations", [])
        }
        apps = {r[c.col("application_id", "applications")]: r for r in self.records("applications")}
        loans = {r[c.col("loan_id")]: r for r in self.records("loans")}
        observations = {}
        for row in self.records("monthly"):
            key = row[c.col("loan_id", "monthly")]
            if key not in loans:
                raise ValueError("Срез ссылается на неизвестный кредит")
            dt = date.fromisoformat(row[c.col("snapshot_date", "monthly")])
            if dt.day != calendar.monthrange(dt.year, dt.month)[1]:
                raise ValueError("Срез должен быть на конец календарного месяца")
            if row[c.col("days_past_due", "monthly")] < 0:
                raise ValueError("DPD не может быть отрицательным")
            status = row[c.col("status", "monthly")]
            if status not in {c.data["active_status"], c.data["closed_status"]}:
                raise ValueError("Неизвестный статус кредита")
            if (
                status == c.data["closed_status"]
                and row[c.col("principal_balance", "monthly")] != 0
            ):
                raise ValueError("Закрытый кредит должен иметь нулевой остаток")
            customer_field = c.tables["monthly"]["fields"].get("customer_id")
            if (
                customer_field
                and row.get(customer_field["name"]) is not None
                and row[customer_field["name"]] != loans[key][c.col("customer_id")]
            ):
                raise ValueError("Клиент среза и выдачи различается")
            observations.setdefault(key, []).append(row)
        if not loans or (not observations and not (quality or {}).get("expected_coverage")):
            raise ValueError("Нужны выдачи и месячные срезы")
        coverage = (quality or {}).get("expected_coverage") or max(
            r[c.col("snapshot_date", "monthly")] for rows in observations.values() for r in rows
        )
        issued_app_ids = set()
        for key, loan in loans.items():
            app_id = loan[c.col("application_id")]
            app = apps.get(app_id)
            if not app or app[c.col("decision", "applications")] != 2:
                raise ValueError("Выдача должна ссылаться на заявку decision=2")
            if app[c.col("customer_id", "applications")] != loan[c.col("customer_id")]:
                raise ValueError("Клиент заявки и выдачи различается")
            issued_app_ids.add(app_id)
            origin = loan[c.col("origination_date")]
            if app[c.col("application_date", "applications")] > origin:
                raise ValueError("Заявка позже выдачи")
            age = loan[c.col("borrower_age")]
            if age is not None and not 18 <= age <= 100:
                raise ValueError("Возраст на выдачу вне 18–100")
            if loan[c.col("original_principal_amount")] <= 0:
                raise ValueError("Сумма выдачи должна быть положительной")
            if loan[c.col("original_term_months")] <= 0 or loan[c.col("interest_rate")] < 0:
                raise ValueError("Неверные параметры кредита")
            rows = sorted(
                observations.get(key, []), key=lambda r: r[c.col("snapshot_date", "monthly")]
            )
            if not rows and not any(k == key for k, _ in excluded):
                raise ValueError("У кредита нет истории")
            expected, closed = month(origin), False
            for row in rows:
                at = row[c.col("snapshot_date", "monthly")]
                while expected < month(at) and (key, expected) in excluded:
                    expected = add_month(expected, 1)
                if closed or month(at) != expected:
                    raise ValueError("Неполная история или срез после закрытия")
                closed = row[c.col("status", "monthly")] == c.data["closed_status"]
                expected = add_month(at, 1)
            while not closed and expected <= month(coverage) and (key, expected) in excluded:
                expected = add_month(expected, 1)
            if not closed and expected <= month(coverage):
                raise ValueError("Нет ожидаемого среза активного кредита")
        for app_id, app in apps.items():
            decision = app[c.col("decision", "applications")]
            if decision not in {0, 1, 2}:
                raise ValueError("decision должен быть 0, 1 или 2")
            if (decision == 2 and app_id not in issued_app_ids
                    and app_id not in (quality or {}).get("unlinked_applications", [])):
                raise ValueError("Заявка decision=2 не имеет выдачи")
