"""Read-only, bounded text-to-SQL on a separate copy of authorised attributes."""

from __future__ import annotations

import sqlite3
import time

import sqlglot
from sqlglot import exp

from .config import quote
from .contracts import Plan
from .data import month


class SqlTool:
    def __init__(self, engine):
        self.engine = engine

    def _tables(self, plan: Plan, scope: str):
        e, c = self.engine, self.engine.c
        e._load()
        selected = e.selected(plan)
        if scope == "current":
            selected = [
                r
                for r in selected
                if (
                    not plan.period_to
                    or month(r[c.col("origination_date")]) <= month(plan.period_to)
                )
                and (
                    plan.view not in {"vintage", "segments"}
                    or not plan.period_from
                    or month(r[c.col("origination_date")]) >= month(plan.period_from)
                )
            ]
        loan_ids = {r[c.col("loan_id")] for r in selected}
        app_ids = {r[c.col("application_id")] for r in selected}
        # Exclude risk components. Critical risk formulas cannot be recreated by model SQL.
        protected = set(
            c.data.get(
                "sql_protected_roles",
                [
                    "principal_balance",
                    "days_past_due",
                    "original_principal_amount",
                    "interest_rate",
                ],
            )
        )
        tables = {}
        for role in c.tables:
            fields = {k: v for k, v in c.tables[role]["fields"].items() if k not in protected}
            rows = e._rows(role)
            if scope == "current":
                if role == "loans":
                    rows = selected
                elif role == "applications":
                    rows = [r for r in rows if r[c.col("application_id", role)] in app_ids]
                else:
                    rows = [
                        r
                        for r in rows
                        if r[c.col("loan_id", role)] in loan_ids
                        and (
                            plan.view != "calendar"
                            or not plan.period_from
                            or month(r[c.col("snapshot_date", role)]) >= month(plan.period_from)
                        )
                        and (
                            plan.view != "calendar"
                            or not plan.period_to
                            or month(r[c.col("snapshot_date", role)]) <= month(plan.period_to)
                        )
                    ]
            tables[c.table(role)] = {"fields": list(fields.values()), "rows": rows}
        return tables

    def schema(self, plan: Plan, scope="current"):
        return {
            name: [{"name": f["name"], "type": f["type"]} for f in table["fields"]]
            for name, table in self._tables(plan, scope).items()
        }

    def run(self, sql: str, plan: Plan, scope="current") -> dict:
        try:
            trees = sqlglot.parse(sql, read="sqlite")
        except sqlglot.errors.SqlglotError as exc:
            raise ValueError("SQL не разобран") from exc
        if len(trees) != 1 or not isinstance(trees[0], exp.Query):
            raise ValueError("Разрешён один запрос SELECT/WITH")
        forbidden = (
            exp.Insert,
            exp.Update,
            exp.Delete,
            exp.Create,
            exp.Drop,
            exp.Command,
            exp.Attach,
            exp.Pragma,
            exp.Into,
        )
        if any(isinstance(node, forbidden) for node in trees[0].walk()):
            raise ValueError("SQL содержит запрещённую операцию")
        db = sqlite3.connect(":memory:")
        try:
            tables = self._tables(plan, scope)
            for name, table in tables.items():
                names = [f["name"] for f in table["fields"]]
                columns = ",".join(
                    quote(f["name"])
                    + " "
                    + (
                        "REAL"
                        if f["type"] in {"MONEY", "REAL"}
                        else "INTEGER"
                        if f["type"] == "INTEGER"
                        else "TEXT"
                    )
                    for f in table["fields"]
                )
                db.execute(f"CREATE TABLE {quote(name)}({columns})")
                db.executemany(
                    f"INSERT INTO {quote(name)} VALUES({','.join('?' for _ in names)})",
                    [tuple(r[n] for n in names) for r in table["rows"]],
                )
            functions = {
                "count",
                "min",
                "max",
                "sum",
                "avg",
                "round",
                "coalesce",
                "ifnull",
                "nullif",
                "abs",
                "lower",
                "upper",
                "length",
                "substr",
                "substring",
                "date",
                "datetime",
                "strftime",
                "cast",
                "typeof",
                "like",
            }

            def authorizer(action, arg1, arg2, _db, _trigger):
                if action in {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE}:
                    return sqlite3.SQLITE_OK
                if action == sqlite3.SQLITE_READ and arg1 in tables:
                    return sqlite3.SQLITE_OK
                if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in functions:
                    return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY

            db.set_authorizer(authorizer)
            deadline = time.monotonic() + 2
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            cursor = db.execute(sql)
            rows = cursor.fetchmany(501)
            if len(rows) > 500:
                raise ValueError("Более 500 строк: агрегируйте или ограничьте SQL-запрос")
            columns = [col[0] for col in cursor.description]
            return {
                "sql": sql,
                "scope": scope,
                "columns": columns,
                "rows": [dict(zip(columns, r)) for r in rows],
                "coverage": self.engine.repo.metadata()["coverage"],
                "note": "Разовая проверка данных; основной анализ не изменён.",
            }
        except sqlite3.Error as exc:
            raise ValueError("SQL отклонён: " + str(exc)) from exc
        finally:
            db.close()
