"""Separate source staging and deterministic assembly; publication uses the existing app."""

from __future__ import annotations

import argparse
from collections import Counter
import calendar
import csv
import hashlib
import io
import json
import zipfile
from datetime import date
from pathlib import Path

from .cleaning import (
    issue,
    clean_auxiliary, clean_inline_features, clean_monthly, clean_overdue, clean_primary, complete_history_masks,
    POLICY_VERSION, SourceRow, decision_code, deduplicate, retain_linked_facts,
)
from .columns import ColumnSetting, ColumnSettings, bind_columns, catalog_for_columns, profile, source_roles
from .config import Catalog
from .data import Repository
from .identity import digest
from .overdue import END, START, apply_overdues, parse_dpd

SOURCES = {
    "applications": "Заявки и выдачи",
    "monthly": "Срезы портфеля",
    "overdue": "Просрочки",
    "features": "Признаки",
    "bki": "Признаки БКИ",
}
CORE = ("applications", "loans", "monthly")
REQUIRED_SOURCES = ("applications", "monthly", "overdue")
ASSEMBLY_VERSION = 6


def source_catalog(catalog):
    """Upgrade input names without rewriting historical catalogs or snapshots."""
    from copy import deepcopy

    data = deepcopy(catalog.data)
    decision = data["tables"]["applications"]["fields"]["decision"]
    if decision["name"].casefold() == "decision":
        previous = decision["name"]
        decision["name"] = "decision"
        for setting in data.get("column_settings", []):
            if setting["source"] == "applications" and setting["field"] == previous:
                setting["field"] = "decision"
    defaults = Catalog().data
    for table, role in (("applications", "decision"), ("monthly", "status")):
        data["tables"][table]["fields"][role].setdefault(
            "value_labels", defaults["tables"][table]["fields"][role]["value_labels"],
        )
    for metric in data["metrics"].values():
        if metric["family"] == "application" and metric["op"] == "count" and metric["title"] == "Заявки":
            metric.update(title="Количество заявок", selection_label="Количество заявок")
    if data != catalog.data:
        data["version"] = "sources." + digest(data)[:16]
    return Catalog(data=data)


def source_keys(kind, catalog):
    role = kind if kind in CORE else "applications"
    if kind == "overdue":
        return [catalog.col("loan_id"), START]
    return [catalog.col(k, role) for k in catalog.tables[role]["key"]]


def validate_source_headers(headers, kind, catalog):
    keys = source_keys(kind, catalog)
    if kind == "overdue":
        required = {*keys, catalog.col("customer_id"), END}
        if not required <= set(headers):
            raise ValueError("FIELD_ABSENT: нужны колонки просрочек " + ", ".join(sorted(required)))
    if kind in {"applications", "monthly"}:
        required = {spec["name"] for role, spec in catalog.tables[kind]["fields"].items()
                    if spec["required"] and role != "days_past_due"}
        if not required <= set(headers):
            raise ValueError("FIELD_ABSENT: отсутствуют системные колонки " + kind)
    if not set(keys) <= set(headers):
        raise ValueError("FIELD_ABSENT: нужны ключи " + ", ".join(keys))
    return keys


def read_source(content, kind, catalog, *, strict_headers=True):
    if kind not in SOURCES and kind != "loans":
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
    keys = (validate_source_headers(headers, kind, catalog)
            if strict_headers else source_keys(kind, catalog))
    rows = []
    try:
        for row in reader:
            if None in row or any(v is None for v in row.values()):
                raise ValueError("Число значений не соответствует заголовкам")
            row = SourceRow({k: v.strip() or None for k, v in row.items()}, line=reader.line_num)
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


def unique(rows, keys, kind, dpd_key=None):
    indexed, count = {}, 0
    for row in rows:
        key = tuple(row[k] for k in keys)
        if key in indexed:
            if indexed[key] != row and dpd_key is not None:
                previous = parse_dpd(indexed[key].get(dpd_key))
                current = parse_dpd(row.get(dpd_key))
                if previous != current:
                    if (previous if previous is not None else -1) > (
                        current if current is not None else -1
                    ):
                        row = indexed[key]
                else:
                    raise ValueError("DUPLICATE_CONFLICT: равный DPD с разными значениями")
            elif indexed[key] != row:
                raise ValueError(
                    f"DUPLICATE_CONFLICT: {kind}; исправьте строки с одинаковым ключом"
                )
            count += 1
        indexed[key] = row
    return [indexed[k] for k in sorted(indexed)], count


def assemble(sources: dict[str, bytes], catalog: Catalog):
    if "loans" not in sources:
        catalog = source_catalog(catalog)
    missing = set(REQUIRED_SOURCES) - sources.keys()
    if missing:
        raise ValueError("FIELD_ABSENT: не загружены " + ", ".join(sorted(missing)))
    report = {
        "status": "READY",
        "cleaning_policy_version": POLICY_VERSION,
        "issues": [],
        "quality": {"status": "COMPLETE", "excluded_observations": []},
        "duplicates": {},
        "joins": {},
        "sources": {},
        "unregistered_features": [],
        "warnings": [],
        "nulls": {},
    }
    tables = {}
    for kind, content in sorted(sources.items()):
        headers, rows, keys = read_source(content, kind, catalog, strict_headers=False)
        headers, rows = bind_columns(headers, rows, kind, catalog)
        validate_source_headers(headers, kind, catalog)
        if kind == "monthly":
            coverage_dates = []
            for row in rows:
                try:
                    at = date.fromisoformat(row[catalog.col("snapshot_date", "monthly")])
                    if at.day == calendar.monthrange(at.year, at.month)[1]:
                        coverage_dates.append(at.isoformat())
                except (ValueError, TypeError):
                    pass
            if coverage_dates:
                report["quality"]["expected_coverage"] = max(coverage_dates)
        for row in rows:
            if kind in CORE:
                for spec in catalog.tables[kind]["fields"].values():
                    if spec.get("source") == kind:
                        row[spec["name"]] = row.get(spec["source_field"])
        tables[kind], report["duplicates"][kind] = deduplicate(
            rows, keys, kind, report["issues"], report["quality"],
            catalog.col("days_past_due", "monthly") if kind == "monthly" else None,
        )
        report["sources"][kind] = {
            "input_rows": len(rows),
            "rows": len(tables[kind]),
            "columns": headers,
            "sha256": hashlib.sha256(content).hexdigest(),
        }
        report["nulls"][kind] = {h: sum(r[h] is None for r in tables[kind]) for h in headers}
    unified = "loans" not in tables
    if unified:
        credit_fields = [spec["name"] for spec in catalog.tables["loans"]["fields"].values()]
        projected = [SourceRow({field: row.get(field) for field in credit_fields},
                               line=getattr(row, "source_line", None))
                     for row in tables["applications"]
                     if decision_code(row.get(catalog.col("decision", "applications"))) == 2]
        tables["loans"], credit_duplicates = deduplicate(
            projected, [catalog.col("loan_id")], "loans", report["issues"], report["quality"],
        )
        report["duplicates"]["applications"] += credit_duplicates
    tables["applications"] = clean_primary(
        tables["applications"], catalog, "applications", report["issues"], report["quality"]
    )
    if unified:
        tables["applications"] = clean_inline_features(tables["applications"], catalog, report["issues"])
    retain_linked_facts(tables, catalog, report["issues"], report["quality"])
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
        rows = clean_auxiliary(
            tables.get(kind, []), apps, catalog, kind, report["issues"]
        )
        tables[kind] = rows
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
                optional = {spec["name"] for spec in catalog.tables["applications"]["fields"].values()
                            if not spec["required"]}
                destinations = {spec["name"] for spec in catalog.tables["applications"]["fields"].values()
                                if spec.get("source") == kind and spec.get("source_field") == name}
                if kind == "features" and name in optional:
                    destinations.add(name)
                if namespaced in apps[key] or namespaced in optional:
                    destinations.add(namespaced)
                for destination in destinations:
                    previous = apps[key].get(destination)
                    if previous is not None and value is not None and previous != value:
                        apps[key][destination] = None
                        extras[key][namespaced] = None
                        issue(report["issues"], kind, getattr(row, "source_line", None),
                              (key,), destination, "VALUE_CONFLICT", "NULL")
                    elif previous is None:
                        apps[key][destination] = value
        report["joins"][kind] = {
            "matched_applications": len(matched),
            "unmatched_applications": len(apps) - len(matched),
            "orphan_rows": sum(
                item["source"] == kind and item["reason"] == "JOIN_MISSING"
                for item in report["issues"]
            ),
            "as_of_missing": sum(not r.get("as_of") for r in rows),
        }
        if kind not in sources and not unified:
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
                if unified or row.get(field["name"]) is None:
                    row[field["name"]] = app.get(source)
        extended = dict(row)
        additions = {"application__" + k: v for k, v in app.items()} | extras[app[app_key]]
        collisions = set(extended) & set(additions)
        registered = {v["name"] for v in catalog.tables["loans"]["fields"].values()
                      if v.get("source") in {"applications", "features", "bki"}}
        if collisions - registered:
            raise ValueError(
                "FIELD_COLLISION: имена исходных полей совпали с именами колонок витрины"
            )
        extended.update(additions)
        mart.append(extended)
    tables["loans"] = clean_primary(
        tables["loans"], catalog, "loans", report["issues"], report["quality"]
    )
    retain_linked_facts(tables, catalog, report["issues"], report["quality"])
    mart_by_id = {row[catalog.col("loan_id")]: row for row in mart}
    mart = [mart_by_id[row[catalog.col("loan_id")]] | row for row in tables["loans"]]
    tables["monthly"] = clean_monthly(
        tables["monthly"], tables["loans"], catalog, report["issues"], report["quality"]
    )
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
    clean_overdue(tables, catalog, report["issues"], report["quality"])
    complete_history_masks(tables, catalog, report["issues"], report["quality"])
    report["overdue"] = apply_overdues(
        tables["loans"], tables["monthly"], tables["overdue"], catalog
    )
    report["unregistered_features"] = sorted(
        set(report["unregistered_features"]) - set(catalog.dimensions())
    )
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
        metadata = validator.upload(bundle, quality=report["quality"])
        report["coverage"], report["counts"] = metadata["coverage"], metadata["counts"]
    finally:
        validator.db.close()
    for source, source_info in report["sources"].items():
        source_info["retained_rows"] = len(tables[source])
    if unified:
        by_application = {row[catalog.col("application_id")]: row for row in tables["loans"]}
        mart = []
        for app in tables["applications"]:
            loan = by_application.get(app[app_key], {})
            mart.append({**{spec["name"]: None for spec in loan_fields.values()},
                         **{key: value for key, value in app.items()
                            if key not in {spec["name"] for spec in loan_fields.values()}
                            or key in {spec["name"] for spec in catalog.tables["applications"]["fields"].values()}},
                         **loan, **extras[app[app_key]]})
        exports.pop(catalog.table("loans") + ".csv", None)
        headers = list(dict.fromkeys([
            *[spec["name"] for spec in catalog.tables["applications"]["fields"].values()],
            *[spec["name"] for spec in loan_fields.values()],
        ]))
        exports[catalog.table("applications") + ".csv"] = encode_csv(mart, headers)
        for item in report["issues"]:
            if item["source"] == "loans":
                item["source"] = "applications"
        report["source_grain"] = "one_application_optional_loan"
        registered = {spec["name"] for table in catalog.tables.values() for spec in table["fields"].values()}
        mapped_fields = {item["field"] for item in catalog.data.get("column_settings", [])
                         if item["source"] == "applications" and item.get("role")}
        report["unregistered_features"] = sorted(set(report["unregistered_features"]) |
            (set(report["sources"]["applications"]["columns"]) - registered - mapped_fields))
    components = report["overdue"]["components"]
    issues = report["issues"]
    artifacts = {
        "catalog.json": json.dumps(catalog.data, ensure_ascii=False, indent=2).encode(),
        "dpd_components.csv": encode_csv(components, [
            "loan_id", "observation_date", "dpd_monthly", "dpd_overdue", "dpd_final", "source",
        ]),
        "data_issues.csv": encode_csv([
            item | {"business_key": json.dumps(item["business_key"], ensure_ascii=False)}
            for item in issues
        ], ["source", "row", "business_key", "field", "reason", "action", "policy_version"]),
    }
    report["overdue"]["component_count"] = len(components)
    report["overdue"]["components"] = components[:100]
    report["issue_count"] = len(issues)
    report["issues"] = issues[:100]
    report["issue_summary"] = {}
    for item in issues:
        key = item["reason"]
        report["issue_summary"][key] = report["issue_summary"].get(key, 0) + 1
    report["outputs"] = ["mart.csv", *artifacts, "report.json"]
    artifacts["report.json"] = json.dumps(report, ensure_ascii=False, indent=2).encode()
    headers = sorted({h for r in mart for h in r} | set(report["unregistered_features"]))
    return {
        "bundle": bundle,
        "tables": exports,
        "artifacts": artifacts,
        "mart": encode_csv(mart, headers),
        "report": report,
    }


class Preparation:
    def __init__(self, repo):
        self.repo = repo
        with repo.lock:
            repo.db.executescript("""
                CREATE TABLE IF NOT EXISTS prep_column_versions(id TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS prep_column_slots(batch_id TEXT PRIMARY KEY, version_id TEXT);
                CREATE TABLE IF NOT EXISTS prep_outputs(build_id TEXT, name TEXT, content BLOB,
                    PRIMARY KEY(build_id,name));
                CREATE TABLE IF NOT EXISTS prep_batches(id TEXT PRIMARY KEY, name TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS prep_sources(id TEXT PRIMARY KEY, kind TEXT, content BLOB, value TEXT);
                CREATE TABLE IF NOT EXISTS prep_source_originals(id TEXT PRIMARY KEY, content BLOB);
                CREATE TABLE IF NOT EXISTS prep_slots(batch_id TEXT, kind TEXT, source_id TEXT,
                    PRIMARY KEY(batch_id,kind));
                CREATE TABLE IF NOT EXISTS prep_batch_builds(batch_id TEXT, build_id TEXT,
                    PRIMARY KEY(batch_id, build_id));
                CREATE TABLE IF NOT EXISTS prep_builds(id TEXT PRIMARY KEY, batch_id TEXT, value TEXT,
                    bundle BLOB, mart BLOB);
            """)
            for table in ("prep_sources", "prep_source_originals", "prep_builds", "prep_outputs", "prep_column_versions"):
                for action in ("UPDATE", "DELETE"):
                    repo.db.execute(
                        f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{action} "
                        f"BEFORE {action} ON {table} BEGIN "
                        "SELECT RAISE(ABORT, 'immutable preparation artifact'); END"
                    )
            repo.db.commit()

    def create(self, name):
        import uuid

        if len(name.strip()) > 100:
            raise ValueError("Название набора должно быть до 100 символов")
        with self.repo.lock:
            bid = uuid.uuid4().hex
            self.repo.db.execute("INSERT INTO prep_batches VALUES(?,?)", (bid, name.strip()))
            self.repo.db.commit()
            return self.batch(bid)

    def _column_configuration(self, bid, catalog=None):
        selected = self.repo.db.execute(
            "SELECT v.id,v.value FROM prep_column_versions v JOIN prep_column_slots s "
            "ON s.version_id=v.id WHERE s.batch_id=?", (bid,),
        ).fetchone()
        if selected:
            return selected["id"], json.loads(selected["value"])
        catalog = catalog or source_catalog(self.repo.catalog)
        settings = catalog.data.get("column_settings", [])
        return digest(settings) if settings else None, settings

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
            version, _ = self._column_configuration(bid)
            name = row["name"]
            if not name:
                refs = {kind: source["id"] for kind, source in sources.items()}
                current = next((build for build in builds
                                if build["sources"] == refs
                                and build["report"].get("column_config_version") == version),
                               builds[0] if builds else None)
                coverage = current["report"]["coverage"] if current else None
                name = "Снимок на " + ".".join(coverage.split("-")[::-1]) if coverage else "Новый набор"
            return dict(row) | {"name": name, "auto_named": not row["name"], "sources": sources,
                                "builds": builds, "column_version": version}

    def batches(self):
        with self.repo.lock:
            batches = [
                self.batch(r[0])
                for r in self.repo.db.execute("SELECT id FROM prep_batches ORDER BY rowid DESC")
            ]
            names = Counter(batch["name"] for batch in batches)
            for batch in batches:
                if batch["auto_named"] and names[batch["name"]] > 1:
                    batch["name"] += " · " + batch["id"][:6]
            return batches

    def delete(self, bid):
        with self.repo.lock, self.repo.db:
            self.batch(bid)
            self.repo.db.execute("DELETE FROM prep_slots WHERE batch_id=?", (bid,))
            self.repo.db.execute("DELETE FROM prep_column_slots WHERE batch_id=?", (bid,))
            self.repo.db.execute("DELETE FROM prep_batch_builds WHERE batch_id=?", (bid,))
            self.repo.db.execute("DELETE FROM prep_batches WHERE id=?", (bid,))
        return {"deleted": bid}

    def stage(self, bid, kind, content, *, format="csv", sheet=None):
        normalized, sheet = self._normalize_source(content, format, sheet)
        with self.repo.lock, self.repo.db:
            self.batch(bid)
            return self._stage(bid, kind, content, normalized, format=format, sheet=sheet)

    def stage_batch(self, name, sources):
        import uuid

        with self.repo.lock, self.repo.db:
            bid = uuid.uuid4().hex
            self.repo.db.execute("INSERT INTO prep_batches VALUES(?,?)", (bid, name))
            for kind, content in sources.items():
                normalized, _ = self._normalize_source(content, "csv", None)
                self._stage(bid, kind, content, normalized)
            return self.batch(bid)

    def _normalize_source(self, content, format, sheet):
        from .source_formats import normalize

        limit = self.repo.catalog.data["limits"]["max_upload_bytes"]
        if len(content) > limit:
            raise ValueError("Слишком большой файл")
        return normalize(content, format, sheet, limit=limit)

    def _stage(self, bid, kind, original, content, *, format="csv", sheet=None):
        headers, rows, _ = read_source(content, kind, self.repo.catalog, strict_headers=False)
        identity = {"kind": kind, "sha256": hashlib.sha256(original).hexdigest()}
        if format != "csv":
            identity.update(format=format, sheet=sheet)
        sid = digest(identity)
        value = {"id": sid, "kind": kind, "columns": headers, "rows": len(rows), "format": format, "sheet": sheet}
        self.repo.db.execute("INSERT OR IGNORE INTO prep_source_originals VALUES(?,?)", (sid, original))
        self.repo.db.execute(
            "INSERT OR IGNORE INTO prep_sources VALUES(?,?,?,?)",
            (sid, kind, content, json.dumps(value)),
        )
        self.repo.db.execute(
            "INSERT OR REPLACE INTO prep_slots VALUES(?,?,?)", (bid, kind, sid)
        )
        if kind == "applications" and self.repo.catalog.col("loan_id") in headers:
            self.repo.db.execute("DELETE FROM prep_slots WHERE batch_id=? AND kind='loans'", (bid,))
        return value

    def remove(self, bid, kind):
        with self.repo.lock:
            self.batch(bid)
            if kind not in SOURCES:
                raise ValueError("Неизвестный источник")
            self.repo.db.execute("DELETE FROM prep_slots WHERE batch_id=? AND kind=?", (bid, kind))
            self.repo.db.commit()
            return self.batch(bid)

    def columns(self, bid):
        with self.repo.lock:
            self.batch(bid)
            catalog = source_catalog(self.repo.catalog)
            version, settings = self._column_configuration(bid, catalog)
            sources = {}
            for source in self.repo.db.execute(
                "SELECT s.kind,s.content FROM prep_slots p JOIN prep_sources s ON s.id=p.source_id "
                "WHERE p.batch_id=?", (bid,),
            ):
                headers, rows, _ = read_source(source["content"], source["kind"], self.repo.catalog, strict_headers=False)
                sources[source["kind"]] = (headers, rows)
            roles = {source: {role: {
                "dtype": spec["type"], "title": spec["title"],
                "protected": role == "as_of" or bool(spec["required"] and role not in self.repo.catalog.data["dimensions"]),
            } for role, spec in source_roles(source, catalog).items()} for source in SOURCES}
            return {"version": version,
                    "columns": profile(sources, catalog, settings), "roles": roles}

    def configure_columns(self, bid, request):
        request = ColumnSettings.model_validate(request)
        with self.repo.lock:
            current = self.columns(bid)
            available = {(c["source"], c["field"]): c for c in current["columns"]}
            seen = set()
            for setting in request.columns:
                key = (setting.source, setting.field)
                if key not in available or key in seen:
                    raise ValueError("Неизвестная или повторная колонка")
                seen.add(key)
                item = available[key]
                role = setting.role or item["role"]
                expected = source_roles(setting.source, self.repo.catalog).get(role) if role else None
                if role and expected is None:
                    raise ValueError("Неизвестная роль источника: " + role)
                if expected is not None and (role == "as_of" or (
                    expected["required"] and role not in self.repo.catalog.data["dimensions"]
                )) and (setting.analytical_enabled or setting.discovery_enabled):
                    raise ValueError("Системный ключ нельзя включать в анализ или поиск")
                if expected is not None and setting.dtype != expected["type"]:
                    raise ValueError("Тип системного поля задаётся зарегистрированной ролью")
                item.update(setting.model_dump())
            converted = any(setting.source == "applications" and
                            available[(setting.source, setting.field)]["role"] == "loan_id"
                            for setting in request.columns)
            if converted:
                available = {key: item for key, item in available.items() if item["source"] != "loans"}
            catalog_for_columns(self.repo.catalog, list(available.values()))
            if converted:
                self.repo.db.execute("DELETE FROM prep_slots WHERE batch_id=? AND kind='loans'", (bid,))
            value = [ColumnSetting.model_validate({
                k: v for k, v in c.items() if k in ColumnSetting.model_fields
            }).model_dump() for c in available.values()]
            version = digest(value)
            self.repo.db.execute("INSERT OR IGNORE INTO prep_column_versions VALUES(?,?)",
                                 (version, json.dumps(value, ensure_ascii=False)))
            self.repo.db.execute("INSERT OR REPLACE INTO prep_column_slots VALUES(?,?)", (bid, version))
            self.repo.db.commit()
            return self.columns(bid)

    def build(self, bid):
        with self.repo.lock:
            self.batch(bid)
            slots = self.repo.db.execute(
                "SELECT s.* FROM prep_slots p JOIN prep_sources s ON s.id=p.source_id WHERE p.batch_id=?",
                (bid,),
            ).fetchall()
            sources = {r["kind"]: r["content"] for r in slots}
            refs = {r["kind"]: r["id"] for r in slots}
            base_catalog = self.repo.catalog
            configured = self.columns(bid)
            input_catalog = source_catalog(base_catalog) if "loans" not in sources else base_catalog
            extra_dimensions = any(
                item["analytical_enabled"] and item["role"] is None
                for item in configured["columns"]
            )
            catalog = (
                catalog_for_columns(input_catalog, configured["columns"])
                if configured["version"] or base_catalog.data.get("column_settings") or extra_dimensions
                else input_catalog
            )
            build_id = digest(
                {"protocol": ASSEMBLY_VERSION, "sources": refs, "catalog": catalog.data,
                 "column_config_version": configured["version"]}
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
            result = assemble(sources, catalog)
            result["report"]["base_catalog_hash"] = digest(base_catalog.data)
            result["report"]["column_config_version"] = configured["version"]
            result["artifacts"]["report.json"] = json.dumps(
                result["report"], ensure_ascii=False, indent=2
            ).encode()
            value = {"id": build_id, "sources": refs, "report": result["report"]}
            self.repo.db.execute(
                "INSERT INTO prep_builds VALUES(?,?,?,?,?)",
                (build_id, bid, json.dumps(value), result["bundle"], result["mart"]),
            )
            self.repo.db.executemany(
                "INSERT INTO prep_outputs VALUES(?,?,?)",
                [(build_id, name, content) for name, content in result["artifacts"].items()],
            )
            self.repo.db.execute(
                "INSERT OR IGNORE INTO prep_batch_builds VALUES(?,?)", (bid, build_id)
            )
            self.repo.db.commit()
            return value

    def output(self, build_id, field):
        if field in {"dpd_components.csv", "data_issues.csv", "report.json", "catalog.json"}:
            with self.repo.lock:
                row = self.repo.db.execute(
                    "SELECT content FROM prep_outputs WHERE build_id=? AND name=?",
                    (build_id, field),
                ).fetchone()
                if row is None:
                    raise ValueError("Результат сборки не найден")
                return row[0]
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

    def publication_quality(self, build_id):
        with self.repo.lock:
            row = self.repo.db.execute(
                "SELECT value FROM prep_builds WHERE id=?", (build_id,)
            ).fetchone()
            if row is None:
                raise ValueError("Сборка не найдена")
            value = json.loads(row[0])
            return value["report"].get("quality", {"status": "COMPLETE"}) | {
                "build_id": build_id, "source_refs": value["sources"],
            }

    def require_attached_build(self, build_id):
        with self.repo.lock:
            if self.repo.db.execute("SELECT 1 FROM prep_batch_builds WHERE build_id=? LIMIT 1",
                                    (build_id,)).fetchone() is None:
                raise ValueError("Сборка больше не относится к наборам загрузки")

    def publication_catalog(self, build_id):
        with self.repo.lock:
            row = self.repo.db.execute("SELECT value FROM prep_builds WHERE id=?", (build_id,)).fetchone()
            if row is None:
                raise ValueError("Сборка не найдена")
            return Catalog(data=json.loads(row[0])["report"]["catalog"])

    def publication_bundle(self, build_id):
        with self.repo.lock:
            row = self.repo.db.execute(
                "SELECT value FROM prep_builds WHERE id=?", (build_id,)
            ).fetchone()
            if row is None:
                raise ValueError("Сборка не найдена")
            catalog = json.loads(row[0])["report"].get("catalog")
            report = json.loads(row[0])["report"]
            if catalog is None or digest(self.repo.catalog.data) not in {
                digest(catalog), report.get("base_catalog_hash"),
            }:
                raise ValueError("Каталог изменился после сборки; соберите витрину заново")
            return self.bundle(build_id)


def main():
    parser = argparse.ArgumentParser(
        description="Сборка витрины из отдельных CSV без изменения рабочей БД"
    )
    for kind in SOURCES:
        parser.add_argument("--" + kind, type=Path, required=kind in REQUIRED_SOURCES)
    parser.add_argument("--loans", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--catalog", type=Path)
    args = parser.parse_args()
    sources = {k: getattr(args, k).read_bytes() for k in (*SOURCES, "loans") if getattr(args, k)}
    try:
        result = assemble(sources, Catalog(args.catalog))
    except ValueError as exc:
        parser.exit(2, str(exc) + "\n")
    args.output.mkdir(parents=True, exist_ok=True)
    outputs = result["tables"] | result["artifacts"] | {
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
