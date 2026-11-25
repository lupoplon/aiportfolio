"""Separate source staging and deterministic assembly; publication uses the existing app."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import zipfile
from datetime import date
from pathlib import Path

from .config import Catalog
from .data import Repository
from .identity import digest
from .overdue import END, START, apply_overdues

SOURCES = {
    "applications": "Анкеты",
    "loans": "Выдачи",
    "monthly": "Срезы портфеля",
    "overdue": "Просрочки",
    "features": "Признаки",
    "bki": "Признаки БКИ",
}
CORE = ("applications", "loans", "monthly")
REQUIRED_SOURCES = (*CORE, "overdue")
ASSEMBLY_VERSION = 3


def read_source(content, kind, catalog):
    if kind not in SOURCES:
        raise ValueError("Неизвестный источник")
    if len(content) > catalog.data["limits"]["max_upload_bytes"]:
        raise ValueError("Слишком большой файл")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeError as exc:
        raise ValueError("Нужен CSV в UTF-8") from exc
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect, strict=True)
    try:
        headers = reader.fieldnames or []
    except csv.Error as exc:
        raise ValueError("Не удалось прочитать заголовки CSV") from exc
    if not headers or len(set(headers)) != len(headers) or any(not h.strip() for h in headers):
        raise ValueError("Пустые или повторяющиеся заголовки")
    role = kind if kind in CORE else "applications"
    keys = [catalog.col(k, role) for k in catalog.tables[role]["key"]]
    if kind == "overdue":
        keys = [catalog.col("loan_id"), START]
        required = {*keys, catalog.col("customer_id"), END}
        if not required <= set(headers):
            raise ValueError("FIELD_ABSENT: нужны колонки просрочек " + ", ".join(sorted(required)))
    if kind == "monthly" and catalog.col("days_past_due", "monthly") in headers:
        raise ValueError(
            "DERIVED_FIELD_NOT_ALLOWED: уберите DPD из срезов; загрузите отдельный файл просрочек"
        )
    if not set(keys) <= set(headers):
        raise ValueError("FIELD_ABSENT: нужны ключи " + ", ".join(keys))
    rows = []
    try:
        for row in reader:
            if None in row or any(v is None for v in row.values()):
                raise ValueError("Число значений не соответствует заголовкам")
            row = {k: v.strip() or None for k, v in row.items()}
            if any(row[k] is None for k in keys) or (
                kind == "overdue" and row[catalog.col("customer_id")] is None
            ):
                raise ValueError("VALUE_MISSING: пустой бизнес-ключ")
            rows.append(row)
            if len(rows) > catalog.data["limits"]["max_source_rows"]:
                raise ValueError("Слишком много строк")
    except csv.Error as exc:
        raise ValueError("Не удалось прочитать CSV") from exc
    return headers, rows, keys


def encode_csv(rows, headers):
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=headers, lineterminator="\n")
    writer.writeheader()
    writer.writerows({h: row.get(h) for h in headers} for row in rows)
    return out.getvalue().encode("utf-8")


def unique(rows, keys, kind):
    indexed, count = {}, 0
    for row in rows:
        key = tuple(row[k] for k in keys)
        if key in indexed:
            if indexed[key] != row:
                raise ValueError(
                    f"DUPLICATE_CONFLICT: {kind}; исправьте строки с одинаковым ключом"
                )
            count += 1
        indexed[key] = row
    return [indexed[k] for k in sorted(indexed)], count


def assemble(sources: dict[str, bytes], catalog: Catalog):
    missing = set(REQUIRED_SOURCES) - sources.keys()
    if missing:
        raise ValueError("FIELD_ABSENT: не загружены " + ", ".join(sorted(missing)))
    report = {
        "status": "READY",
        "duplicates": {},
        "joins": {},
        "sources": {},
        "unregistered_features": [],
        "warnings": [],
        "nulls": {},
    }
    tables = {}
    for kind, content in sorted(sources.items()):
        headers, rows, keys = read_source(content, kind, catalog)
        tables[kind], report["duplicates"][kind] = unique(rows, keys, kind)
        report["sources"][kind] = {
            "rows": len(tables[kind]),
            "columns": headers,
            "sha256": hashlib.sha256(content).hexdigest(),
        }
        report["nulls"][kind] = {h: sum(r[h] is None for r in tables[kind]) for h in headers}
    for row in tables["applications"]:
        absent = [
            spec["name"]
            for spec in catalog.tables["applications"]["fields"].values()
            if spec["required"] and row.get(spec["name"]) is None
        ]
        if absent:
            raise ValueError("FIELD_ABSENT: applications: " + ", ".join(absent))
    report["catalog_version"] = catalog.data["version"]
    report["catalog"] = json.loads(json.dumps(catalog.data))
    report["assembly_version"] = ASSEMBLY_VERSION
    app_key = catalog.col("application_id", "applications")
    apps = {r[app_key]: r for r in tables["applications"]}
    extras = {k: {} for k in apps}
    for kind in ("features", "bki"):
        rows = tables.get(kind, [])
        matched = set()
        report["unregistered_features"].extend(
            kind + "__" + name
            for name in report["sources"].get(kind, {}).get("columns", [])
            if name != app_key
        )
        for row in rows:
            key = row[app_key]
            if key not in apps:
                raise ValueError(f"JOIN_MISSING: {kind} ссылается на неизвестную анкету")
            matched.add(key)
            if row.get("as_of") and date.fromisoformat(row["as_of"]) > date.fromisoformat(
                apps[key][catalog.col("application_date", "applications")]
            ):
                raise ValueError("FUTURE_FEATURE: признак получен после даты заявки")
            for name, value in row.items():
                if name == app_key:
                    continue
                namespaced = kind + "__" + name
                extras[key][namespaced] = value
                report["unregistered_features"].append(namespaced)
                # Only general, registered optional attributes may enrich applications.
                optional = {
                    s["name"]
                    for s in catalog.tables["applications"]["fields"].values()
                    if not s["required"]
                }
                if kind == "features" and name in optional:
                    previous = apps[key].get(name)
                    if previous is not None and value is not None and previous != value:
                        raise ValueError("VALUE_CONFLICT: признак противоречит анкете: " + name)
                    if previous is None:
                        apps[key][name] = value
        report["joins"][kind] = {
            "matched_applications": len(matched),
            "unmatched_applications": len(apps) - len(matched),
            "orphan_rows": 0,
            "as_of_missing": sum(not r.get("as_of") for r in rows),
        }
        if kind not in sources:
            report["warnings"].append(kind + ": источник не загружен; признаки недоступны")
        elif any(not r.get("as_of") for r in rows):
            report["warnings"].append(
                kind + ": время получения не передано; принадлежность дате заявки не проверена"
            )
    mart = []
    loan_app = catalog.col("application_id", "loans")
    loan_fields = catalog.tables["loans"]["fields"]
    for row in tables["loans"]:
        app = apps.get(row[loan_app])
        if app is None:
            raise ValueError("JOIN_MISSING: выдача ссылается на неизвестную анкету")
        for role, field in loan_fields.items():
            if role in catalog.tables["applications"]["fields"] and role not in {"application_id"}:
                source = catalog.col(role, "applications")
                if row.get(field["name"]) is None:
                    row[field["name"]] = app.get(source)
        extended = dict(row)
        additions = {"application__" + k: v for k, v in app.items()} | extras[app[app_key]]
        if set(extended) & set(additions):
            raise ValueError(
                "FIELD_COLLISION: имена исходных полей совпали с именами колонок витрины"
            )
        extended.update(additions)
        mart.append(extended)
    for kind in CORE:
        for row in tables[kind]:
            absent = [
                s["name"]
                for role, s in catalog.tables[kind]["fields"].items()
                if s["required"]
                and not (kind == "monthly" and role == "days_past_due")
                and row.get(s["name"]) is None
            ]
            if absent:
                raise ValueError("FIELD_ABSENT: " + kind + ": " + ", ".join(absent))
    report["overdue"] = apply_overdues(
        tables["loans"], tables["monthly"], tables["overdue"], catalog
    )
    report["unregistered_features"] = sorted(set(report["unregistered_features"]))
    # The established importer is the sole authority for types, relations and history.
    out = io.BytesIO()
    exports = {}
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for kind in CORE:
            fields = catalog.tables[kind]["fields"]
            headers = [s["name"] for s in fields.values()]
            for row in tables[kind]:
                absent = [
                    s["name"]
                    for s in fields.values()
                    if s["required"] and row.get(s["name"]) is None
                ]
                if absent:
                    raise ValueError("FIELD_ABSENT: " + kind + ": " + ", ".join(absent))
            info = zipfile.ZipInfo(catalog.table(kind) + ".csv", date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            exports[catalog.table(kind) + ".csv"] = encode_csv(tables[kind], headers)
            archive.writestr(info, exports[catalog.table(kind) + ".csv"])
    bundle = out.getvalue()
    if len(bundle) > catalog.data["limits"]["max_upload_bytes"]:
        raise ValueError("Собранный архив превышает лимит загрузки")
    validator = Repository(":memory:", catalog)
    try:
        metadata = validator.upload(bundle)
        report["coverage"], report["counts"] = metadata["coverage"], metadata["counts"]
    finally:
        validator.db.close()
    headers = sorted({h for r in mart for h in r} | set(report["unregistered_features"]))
    return {
        "bundle": bundle,
        "tables": exports,
        "mart": encode_csv(mart, headers),
        "report": report,
    }


class Preparation:
    def __init__(self, repo):
        self.repo = repo
        with repo.lock:
            repo.db.executescript("""
                CREATE TABLE IF NOT EXISTS prep_batches(id TEXT PRIMARY KEY, name TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS prep_sources(id TEXT PRIMARY KEY, kind TEXT, content BLOB, value TEXT);
                CREATE TABLE IF NOT EXISTS prep_slots(batch_id TEXT, kind TEXT, source_id TEXT,
                    PRIMARY KEY(batch_id,kind));
                CREATE TABLE IF NOT EXISTS prep_batch_builds(batch_id TEXT, build_id TEXT,
                    PRIMARY KEY(batch_id, build_id));
                CREATE TABLE IF NOT EXISTS prep_builds(id TEXT PRIMARY KEY, batch_id TEXT, value TEXT,
                    bundle BLOB, mart BLOB);
            """)
            for table in ("prep_sources", "prep_builds"):
                for action in ("UPDATE", "DELETE"):
                    repo.db.execute(
                        f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{action} "
                        f"BEFORE {action} ON {table} BEGIN "
                        "SELECT RAISE(ABORT, 'immutable preparation artifact'); END"
                    )
            repo.db.commit()

    def create(self, name):
        import uuid

        if not name.strip() or len(name) > 100:
            raise ValueError("Нужно имя набора, до 100 символов")
        with self.repo.lock:
            bid = uuid.uuid4().hex
            self.repo.db.execute("INSERT INTO prep_batches VALUES(?,?)", (bid, name.strip()))
            self.repo.db.commit()
            return self.batch(bid)

    def batch(self, bid):
        with self.repo.lock:
            row = self.repo.db.execute("SELECT * FROM prep_batches WHERE id=?", (bid,)).fetchone()
            if row is None:
                raise ValueError("Набор не найден")
            sources = {
                r["kind"]: json.loads(r["value"])
                for r in self.repo.db.execute(
                    "SELECT s.kind,s.value FROM prep_slots p JOIN prep_sources s ON s.id=p.source_id WHERE p.batch_id=?",
                    (bid,),
                )
            }
            builds = [
                json.loads(r[0])
                for r in self.repo.db.execute(
                    "SELECT b.value FROM prep_builds b JOIN prep_batch_builds p ON p.build_id=b.id WHERE p.batch_id=? ORDER BY p.rowid DESC",
                    (bid,),
                )
            ]
            return dict(row) | {"sources": sources, "builds": builds}

    def batches(self):
        with self.repo.lock:
            return [
                self.batch(r[0])
                for r in self.repo.db.execute("SELECT id FROM prep_batches ORDER BY rowid DESC")
            ]

    def stage(self, bid, kind, content):
        with self.repo.lock:
            self.batch(bid)
            headers, rows, _ = read_source(content, kind, self.repo.catalog)
            sid = digest({"kind": kind, "sha256": hashlib.sha256(content).hexdigest()})
            value = {"id": sid, "kind": kind, "columns": headers, "rows": len(rows)}
            self.repo.db.execute(
                "INSERT OR IGNORE INTO prep_sources VALUES(?,?,?,?)",
                (sid, kind, content, json.dumps(value)),
            )
            self.repo.db.execute(
                "INSERT OR REPLACE INTO prep_slots VALUES(?,?,?)", (bid, kind, sid)
            )
            self.repo.db.commit()
            return value

    def remove(self, bid, kind):
        with self.repo.lock:
            self.batch(bid)
            if kind not in SOURCES:
                raise ValueError("Неизвестный источник")
            self.repo.db.execute("DELETE FROM prep_slots WHERE batch_id=? AND kind=?", (bid, kind))
            self.repo.db.commit()
            return self.batch(bid)

    def build(self, bid):
        with self.repo.lock:
            self.batch(bid)
            slots = self.repo.db.execute(
                "SELECT s.* FROM prep_slots p JOIN prep_sources s ON s.id=p.source_id WHERE p.batch_id=?",
                (bid,),
            ).fetchall()
            sources = {r["kind"]: r["content"] for r in slots}
            refs = {r["kind"]: r["id"] for r in slots}
            build_id = digest(
                {"protocol": ASSEMBLY_VERSION, "sources": refs, "catalog": self.repo.catalog.data}
            )
            old = self.repo.db.execute(
                "SELECT value FROM prep_builds WHERE id=?", (build_id,)
            ).fetchone()
            if old:
                self.repo.db.execute(
                    "INSERT OR IGNORE INTO prep_batch_builds VALUES(?,?)", (bid, build_id)
                )
                self.repo.db.commit()
                return json.loads(old[0])
            result = assemble(sources, self.repo.catalog)
            value = {"id": build_id, "sources": refs, "report": result["report"]}
            self.repo.db.execute(
                "INSERT INTO prep_builds VALUES(?,?,?,?,?)",
                (build_id, bid, json.dumps(value), result["bundle"], result["mart"]),
            )
            self.repo.db.execute(
                "INSERT OR IGNORE INTO prep_batch_builds VALUES(?,?)", (bid, build_id)
            )
            self.repo.db.commit()
            return value

    def output(self, build_id, field):
        if field not in {"bundle", "mart"}:
            raise ValueError("Неизвестный результат сборки")
        with self.repo.lock:
            row = self.repo.db.execute(
                "SELECT bundle,mart FROM prep_builds WHERE id=?", (build_id,)
            ).fetchone()
            if row is None:
                raise ValueError("Сборка не найдена")
            return row[field]

    def bundle(self, build_id):
        return self.output(build_id, "bundle")

    def publication_bundle(self, build_id):
        with self.repo.lock:
            row = self.repo.db.execute(
                "SELECT value FROM prep_builds WHERE id=?", (build_id,)
            ).fetchone()
            if row is None:
                raise ValueError("Сборка не найдена")
            catalog = json.loads(row[0])["report"].get("catalog")
            if catalog is None or digest(catalog) != digest(self.repo.catalog.data):
                raise ValueError("Каталог изменился после сборки; соберите витрину заново")
            return self.bundle(build_id)


def main():
    parser = argparse.ArgumentParser(
        description="Сборка витрины из отдельных CSV без изменения рабочей БД"
    )
    for kind in SOURCES:
        parser.add_argument("--" + kind, type=Path, required=kind in REQUIRED_SOURCES)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--catalog", type=Path)
    args = parser.parse_args()
    sources = {k: getattr(args, k).read_bytes() for k in SOURCES if getattr(args, k)}
    try:
        result = assemble(sources, Catalog(args.catalog))
    except ValueError as exc:
        parser.exit(2, str(exc) + "\n")
    args.output.mkdir(parents=True, exist_ok=True)
    outputs = result["tables"] | {
        "mart.csv": result["mart"],
        "report.json": json.dumps(result["report"], ensure_ascii=False, indent=2).encode(),
    }
    for name, content in outputs.items():
        path = args.output / name
        if path.exists() and path.read_bytes() != content:
            parser.exit(2, "Результат уже существует: выберите новую папку output\n")
    for name, content in outputs.items():
        (args.output / name).write_bytes(content)
    print("Собраны таблицы анализа, mart.csv и report.json в " + str(args.output))


if __name__ == "__main__":
    main()
