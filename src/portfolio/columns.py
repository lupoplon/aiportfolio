"""Typed source-column settings and deterministic catalog extensions."""

from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation
import re
from typing import Literal

from pydantic import Field, model_validator

from .config import Catalog
from .contracts import Strict
from .identity import digest

# Fields with a known interpretation at application or origination time.
_CUSTOMER_ANALYSIS_FIELDS = frozenset({
    "модельный pd", "Кредитный рейтинг", "Бакеты рейтинг", "Канал", "Партнер",
    "Регион", "тип населенного пункта", "Возраст", "бакеты возраст",
    "Подтвержденный доход", "Бакеты подтвержденный доход", "ПДН", "Бакет ПДН",
    "Сфера деятельности бакеты", "срок", "Наименование продукта",
})

SOURCE_KINDS = Literal["applications", "loans", "monthly", "overdue", "features", "bki"]


class ColumnSetting(Strict):
    source: SOURCE_KINDS
    field: str = Field(min_length=1, max_length=128)
    dtype: Literal["TEXT", "REAL", "INTEGER", "MONEY", "DATE"]
    role: str | None = Field(default=None, max_length=100)
    analytical_enabled: bool = False
    discovery_enabled: bool = False
    title: str = Field(default="", max_length=100)
    unit: Literal["number", "ratio", "RUB", "date", "category"] | None = None


    @model_validator(mode="after")
    def consistent(self):
        # Kept in persisted DTOs for compatibility; new settings use one set.
        self.discovery_enabled = self.analytical_enabled
        allowed = {"RUB": {"MONEY"}, "ratio": {"REAL", "INTEGER"},
                   "number": {"REAL", "INTEGER"}, "date": {"DATE"}, "category": {"TEXT"}}
        if self.unit is not None and self.dtype not in allowed[self.unit]:
            raise ValueError("Единицы не соответствуют типу колонки")
        return self


class ColumnSettings(Strict):
    columns: list[ColumnSetting] = Field(max_length=200)


def suggested_type(values):
    known = [v for v in values if v is not None]
    if not known:
        return "TEXT"
    try:
        numbers = [Decimal(v) for v in known]
        if all(v.is_finite() for v in numbers):
            return "INTEGER" if all(v == v.to_integral_value() for v in numbers) else "REAL"
    except InvalidOperation:
        pass
    try:
        for value in known:
            date.fromisoformat(value)
        return "DATE"
    except ValueError:
        return "TEXT"


def logical_name(source, field):
    safe = re.sub(r"[^A-Za-z0-9_]", "_", field)
    if safe != field:
        safe = safe[:60] + "_" + digest({"source": source, "field": field})[:8]
    return safe if source == "applications" else source + "__" + safe


def source_roles(source, catalog):
    if source in catalog.tables:
        roles = {role: spec for role, spec in catalog.tables[source]["fields"].items()
                 if not spec.get("source")}
        if source == "applications":
            for role, spec in catalog.tables["loans"]["fields"].items():
                if role not in roles and not spec.get("source"):
                    roles[role] = spec
        return roles
    roles = {
        "application_id": catalog.tables["applications"]["fields"]["application_id"],
        "as_of": {"name": "as_of", "type": "DATE", "required": False, "title": "Дата признака"},
    }
    if source == "features":
        roles.update({role: spec for role, spec in catalog.tables["applications"]["fields"].items()
                      if not spec["required"] and not spec.get("source")})
    if source == "overdue":
        roles = {role: catalog.tables["loans"]["fields"][role] for role in ("loan_id", "customer_id")}
        roles.update({name: {"name": name, "type": "DATE", "required": name == "overdue_start_date",
                            "title": name} for name in ("overdue_start_date", "overdue_end_date")})
    return roles


def bind_columns(headers, rows, source, catalog):
    from .cleaning import SourceRow

    roles = source_roles(source, catalog)
    mappings: dict[str, str] = {}
    for setting in catalog.data.get("column_settings", []):
        if setting["source"] != source or setting.get("role") is None or setting["field"] not in headers:
            continue
        role = setting["role"]
        if role not in roles:
            raise ValueError("Неизвестная роль источника: " + role)
        target = roles[role]["name"]
        field = setting["field"]
        if target != field and (target in headers or target in mappings.values()):
            raise ValueError("Неоднозначное сопоставление системного поля: " + role)
        mappings[field] = target
    result = []
    for row in rows:
        normalized = SourceRow(row, line=getattr(row, "source_line", None))
        for field, target in mappings.items():
            normalized[target] = row.get(field)
        result.append(normalized)
    return list(dict.fromkeys([*headers, *mappings.values()])), result


def profile(sources, catalog, settings):
    configured = {(s["source"], s["field"]): s for s in settings}
    columns = []
    for source, (headers, rows) in sources.items():
        registered = source_roles(source, catalog)
        customer_example = source == "applications" and _CUSTOMER_ANALYSIS_FIELDS <= set(headers)
        by_name = {spec["name"]: (role, spec) for role, spec in registered.items()}
        for field in list(dict.fromkeys([*headers, *[f for s, f in configured if s == source]])):
            present = field in headers
            known = by_name.get(field)
            key = (source, field)
            setting = configured.get(key)
            role = (setting or {}).get("role") or (known[0] if known else None)
            mapped = source_roles(source, catalog).get(role) if role else None
            if role and mapped is None:
                raise ValueError("Неизвестная роль источника: " + role)
            protected = bool(mapped and mapped["required"] and role not in catalog.data["dimensions"])
            if source in {"features", "bki"} and field in {catalog.col("application_id", "applications"), "as_of"}:
                protected = True
            dtype = mapped["type"] if mapped else known[1]["type"] if known else suggested_type([r.get(field) for r in rows])
            values = [r.get(field) for r in rows] if present else []
            defaults = {
                "source": source, "field": field, "dtype": dtype,
                "analytical_enabled": bool(
                    known and role in catalog.data["dimensions"]
                    or customer_example and present and not role and field in _CUSTOMER_ANALYSIS_FIELDS
                ),
                "discovery_enabled": False, "title": known[1]["title"] if known else field,
                "unit": None,
            }
            item = defaults | (setting or {})
            item["discovery_enabled"] = bool(item["analytical_enabled"] and present)
            columns.append(item | {
                "logical_name": mapped["name"] if mapped else known[1]["name"] if known else logical_name(source, field),
                "role": role, "protected": protected, "present": present,
                "missing_count": sum(v is None for v in values),
                "distinct_count": len({v for v in values if v is not None}),
                "row_count": len(rows), "value_labels": (mapped or {}).get("value_labels", {}),
            })
    for key, setting in configured.items():
        if key[0] not in sources:
            columns.append(setting | {"logical_name": logical_name(*key), "role": None,
                "protected": False, "present": False, "missing_count": 0,
                "distinct_count": 0, "row_count": 0})
    return sorted(columns, key=lambda item: (item["source"], item["field"]))


def catalog_for_columns(base, columns):
    data = deepcopy(base.data)
    candidates = {}
    for item in columns:
        if not item["protected"] and item["role"] is None:
            candidates.setdefault(item["logical_name"], []).append(item)
    owners = {}
    for name, items in candidates.items():
        enabled = [item for item in items if item["analytical_enabled"]]
        owners[name] = min(enabled or items, key=lambda item: (
            not item["present"], item["source"] != "applications", item["source"], item["field"],
        ))
    for item in columns:
        source, field = item["source"], item["field"]
        if item["protected"]:
            if item["analytical_enabled"] or item["discovery_enabled"]:
                raise ValueError("Системный ключ/время признака не включается в поиск или разрезы")
            continue
        if item["role"] is None and owners[item["logical_name"]] is not item:
            continue
        if item["role"] is not None:
            role = item["role"]
            peers = [c for c in columns if c.get("role") == role and not c["protected"]]
            present = any(c["present"] for c in peers)
            enabled = any(c["analytical_enabled"] for c in peers)
            search = enabled and present
            for table in data["tables"].values():
                if role in table["fields"]:
                    table["fields"][role].update(present=present, discovery_enabled=search)
            if not enabled and role in data["dimensions"]:
                data["dimensions"].remove(role)
            elif enabled and role not in data["dimensions"]:
                data["dimensions"].append(role)
            continue
        if not item["analytical_enabled"]:
            name = item["logical_name"]
            if name in data["dimensions"]:
                data["dimensions"].remove(name)
            for table in data["tables"].values():
                if name in table["fields"] and table["fields"][name].get("source") == source:
                    table["fields"][name].update(
                        type=item["dtype"], present=item["present"], discovery_enabled=False,
                    )
            continue
        if source not in {"applications", "loans", "features", "bki"}:
            raise ValueError("Новый аналитический признак должен относиться к заявке/выдаче")
        name = item["logical_name"]
        spec = {
            "name": name, "type": item["dtype"], "required": False,
            "title": item["title"] or field, "unit": item["unit"],
            "source": source, "source_field": field, "present": item["present"],
            "discovery_enabled": bool(item["analytical_enabled"] and item["present"]),
        }
        for role in ("applications", "loans"):
            if source == "loans" and role == "applications":
                continue
            data["tables"][role]["fields"][name] = deepcopy(spec)
        if name not in data["dimensions"]:
            data["dimensions"].append(name)
    data["column_settings"] = [ColumnSetting.model_validate({
        key: value for key, value in item.items() if key in ColumnSetting.model_fields
    }).model_dump() for item in columns]
    data["base_registry_version"] = base.data.get("base_registry_version", base.data["version"])
    data["version"] = "columns." + digest({k: v for k, v in data.items() if k != "version"})[:16]
    return Catalog(data=data)
