"""Configuration owns physical names, registered definitions and source contracts."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path

IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def quote(name: str) -> str:
    """Only configured identifiers may be interpolated into SQL."""
    if not IDENTIFIER.fullmatch(name):
        raise ValueError(f"Недопустимый идентификатор: {name}")
    return '"' + name + '"'


class Catalog:
    def __init__(self, path: str | Path | None = None, data: dict | None = None):
        self.data = data or json.loads(
            Path(path or Path(__file__).parent / "resources/catalog.json").read_text()
        )
        self.tables = self.data["tables"]
        self.metrics = self.data["metrics"]
        for table in self.tables.values():
            quote(table["name"])
            names = [f["name"] for f in table["fields"].values()]
            if len(names) != len(set(names)):
                raise ValueError("Повторяющиеся имена полей")
            for name in names:
                quote(name)

    def table(self, role: str) -> str:
        return self.tables[role]["name"]

    def col(self, role: str, table: str = "loans") -> str:
        return self.tables[table]["fields"][role]["name"]

    def field(self, name: str, table: str = "loans") -> tuple[str, dict]:
        for role, spec in self.tables[table]["fields"].items():
            if spec["name"] == name:
                return role, spec
        raise ValueError(f"Неизвестное поле: {name}")

    def dimensions(self) -> list[str]:
        return [self.col(role) for role in self.data["dimensions"]]

    def metric_title(self, name):
        spec = self.metrics[name]
        if spec["family"] == "application":
            if spec["op"] == "count" and spec["title"] == "Заявки":
                return "Количество заявок"
            if spec["op"] == "approval_ratio" and spec["title"] == "Approval rate":
                return "Доля одобренных заявок"
        return re.sub("плохой остаток", "сумма", spec["title"], flags=re.IGNORECASE)

    def public(self) -> dict:
        tables = deepcopy(self.tables)
        defaults = Catalog().data
        for table_role, table in tables.items():
            for role, spec in table["fields"].items():
                labels = defaults["tables"].get(table_role, {}).get("fields", {}).get(role, {}).get("value_labels")
                if labels and "value_labels" not in spec:
                    if table_role == "monthly" and role == "status":
                        labels = {self.data[key]: labels[defaults[key]] for key in ("active_status", "closed_status")}
                    spec["value_labels"] = labels
        metrics = {key: dict(spec) for key, spec in self.metrics.items()}
        for name, spec in metrics.items():
            title = self.metric_title(name)
            if title != spec["title"] or spec.get("op") == "bad_amount":
                spec.update(title=title, selection_label=title)
            if "description" in spec:
                spec["description"] = re.sub("плохой остаток", "Сумма", spec["description"], flags=re.IGNORECASE)
        return {
            "tables": tables,
            "metrics": metrics,
            "views": self.data.get("views", {}),
            "dimensions": self.dimensions(),
            "default_buckets": {
                self.col(role): spec for role, spec in self.data["default_buckets"].items()
            },
            "presets": self.data["presets"],
            "money_storage": "Целые копейки; аналитические значения и фильтры в RUB.",
            "lifecycle": {
                "active": self.data["active_status"],
                "closed": self.data["closed_status"],
            },
            "decision": tables["applications"]["fields"]["decision"].get("value_labels", {}),
        }
