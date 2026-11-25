"""Deterministic source-quality decisions, shared by HTML and CLI preparation."""

import calendar
from collections import defaultdict
from datetime import date

from .overdue import END, START, parse_dpd
from .periods import add_month, month
from decimal import Decimal, InvalidOperation

POLICY_VERSION = "1.0"


class SourceRow(dict):
    """Source line is provenance, never an analytical feature or CSV column."""

    def __init__(self, values, *, line=None):
        super().__init__(values)
        self.source_line = line



def issue(issues, source, row_number, key, field, reason, action):
    issues.append({
        "source": source, "row": row_number, "business_key": list(key),
        "field": field, "reason": reason, "action": action,
        "policy_version": POLICY_VERSION,
    })


def valid_value(raw, spec):
    if raw is None:
        return not spec.get("required", False)
    try:
        kind = spec["type"]
        if kind == "DATE":
            date.fromisoformat(str(raw))
        elif kind in {"INTEGER", "REAL", "MONEY"}:
            value = Decimal(str(raw))
            if not value.is_finite():
                return False
            if kind == "INTEGER" and (
                value != value.to_integral_value() or abs(value) > 2**63 - 1
            ):
                return False
            if kind == "REAL" and not float("-inf") < float(value) < float("inf"):
                return False
            exponent = value.as_tuple().exponent
            if kind == "MONEY" and (
                value < 0 or not isinstance(exponent, int) or exponent < -2 or value * 100 > 2**63 - 1
            ):
                return False
        return True
    except (ValueError, InvalidOperation, OverflowError):
        return False


def clean_auxiliary(rows, apps, catalog, source, issues):
    key_field = catalog.col("application_id", "applications")
    known = {v["name"]: v for v in catalog.tables["applications"]["fields"].values()}
    source_fields = {v["source_field"]: v for v in known.values() if v.get("source") == source}
    result = []
    for number, original in enumerate(rows, 2):
        number = getattr(original, "source_line", None) or number
        row = SourceRow(original, line=number)
        key = (row.get(key_field),)
        if key[0] not in apps:
            issue(issues, source, number, key, key_field, "JOIN_MISSING", "EXCLUDE")
            continue
        if row.get("as_of"):
            try:
                future = date.fromisoformat(row["as_of"]) > date.fromisoformat(
                    apps[key[0]][catalog.col("application_date", "applications")]
                )
            except ValueError:
                future = True
            if future:
                for field in row:
                    if field != key_field:
                        row[field] = None
                        issue(issues, source, number, key, field, "FUTURE_FEATURE", "NULL")
        for field, raw in row.items():
            spec = source_fields.get(field) or known.get(source + "__" + field)
            if spec is None and source == "features":
                spec = known.get(field)
            if field == key_field or spec is None:
                continue
            if not valid_value(raw, spec | {"required": False}):
                row[field] = None
                issue(issues, source, number, key, field, "TYPE_CONFLICT", "NULL")
        result.append(row)
    return result


def clean_monthly(rows, loans, catalog, issues, quality):
    fields = catalog.tables["monthly"]["fields"]
    loan_key = catalog.col("loan_id", "monthly")
    at_key = catalog.col("snapshot_date", "monthly")
    dpd_key = catalog.col("days_past_due", "monthly")
    by_loan = {r[catalog.col("loan_id")]: r for r in loans}
    result = []
    for number, row in enumerate(rows, 2):
        number = getattr(row, "source_line", None) or number
        invalid = False
        key = (row.get(loan_key), row.get(at_key))
        for field in fields.values():
            name = field["name"]
            spec = field | {"required": False} if name == dpd_key else field
            valid = valid_value(row.get(name), spec)
            if valid and name == dpd_key:
                try:
                    parse_dpd(row.get(name))
                except ValueError:
                    valid = False
            if not valid:
                issue(issues, "monthly", number, key, name, "TARGET_INVALID", "EXCLUDE")
                invalid = True
        if not invalid:
            at = date.fromisoformat(row[at_key])
            loan = by_loan[key[0]]
            bad_fields = []
            if at.day != calendar.monthrange(at.year, at.month)[1] or (
                at.isoformat() < loan[catalog.col("origination_date")]
            ):
                bad_fields.append(at_key)
            status_key = catalog.col("status", "monthly")
            status = row[status_key]
            if status not in {catalog.data["active_status"], catalog.data["closed_status"]}:
                bad_fields.append(status_key)
            balance_key = catalog.col("principal_balance", "monthly")
            if status == catalog.data["closed_status"] and Decimal(row[balance_key]) != 0:
                bad_fields.append(balance_key)
            customer = fields.get("customer_id", {}).get("name")
            if customer and row.get(customer) is not None and (
                row[customer] != loan[catalog.col("customer_id")]
            ):
                bad_fields.append(customer)
            for field in bad_fields:
                issue(issues, "monthly", number, key, field, "VALUE_INVALID", "EXCLUDE")
            invalid = bool(bad_fields)
        if invalid:
            exclude_key(quality, "monthly", key)
        else:
            result.append(row)
    closed_at: dict[str, str] = {}
    for row in result:
        if row[catalog.col("status", "monthly")] == catalog.data["closed_status"]:
            closed_key, closed_date = row[loan_key], row[at_key]
            closed_at[closed_key] = min(closed_at.get(closed_key, closed_date), closed_date)
    kept = []
    for row in result:
        observed_key, observed_date = row[loan_key], row[at_key]
        if observed_key in closed_at and observed_date > closed_at[observed_key]:
            issue(issues, "monthly", getattr(row, "source_line", None),
                  (observed_key, observed_date), at_key, "AFTER_CLOSURE", "EXCLUDE")
            exclude_key(quality, "monthly", (observed_key, observed_date))
        else:
            kept.append(row)
    return kept


def complete_history_masks(tables, catalog, issues, quality):
    loan_key, at_key = catalog.col("loan_id", "monthly"), catalog.col("snapshot_date", "monthly")
    observed = {(row[loan_key], month(row[at_key])) for row in tables["monthly"]}
    closed_by_loan = defaultdict(list)
    for row in tables["monthly"]:
        if row[catalog.col("status", "monthly")] == catalog.data["closed_status"]:
            closed_by_loan[row[loan_key]].append(month(row[at_key]))
    available_dates = [row[at_key] for row in tables["monthly"]]
    coverage = quality.get("expected_coverage") or max(available_dates, default=None)
    if coverage is None:
        raise ValueError("NO_USABLE_BASE: неизвестно покрытие месячных наблюдений")
    quality["excluded_observations"] = [
        item for item in quality["excluded_observations"]
        if valid_value(item.get("observation_date"), {"type": "DATE", "required": True})
    ]
    quality["excluded_observations"] = list({
        (r["loan_id"], r["observation_date"]): r for r in quality["excluded_observations"]
    }.values())
    for source, keys in quality.get("excluded_keys", {}).items():
        quality["excluded_keys"][source] = [list(k) for k in dict.fromkeys(map(tuple, keys))]
    already = {(r["loan_id"], month(r["observation_date"]))
               for r in quality["excluded_observations"]}
    count = 0
    for loan in tables["loans"]:
        key = loan[catalog.col("loan_id")]
        closed = closed_by_loan[key]
        stop = min(closed) if closed else month(coverage)
        current = month(loan[catalog.col("origination_date")])
        while current <= stop:
            count += 1
            if count > catalog.data["limits"]["max_source_rows"]:
                raise ValueError("COVERAGE_LIMIT: ожидаемая история превышает лимит")
            if (key, current) not in observed and (key, current) not in already:
                dt = date.fromisoformat(current)
                end = dt.replace(day=calendar.monthrange(dt.year, dt.month)[1]).isoformat()
                issue(issues, "monthly", None, (key, end), None, "MISSING_OBSERVATION", "UNKNOWN")
                exclude_key(quality, "monthly", (key, end))
            current = add_month(current, 1)


def exclude_key(quality, source, key):
    quality["status"] = "PARTIAL"
    keys = quality.setdefault("excluded_keys", {}).setdefault(source, [])
    keys.append(list(key))
    if source == "monthly":
        item = {"loan_id": key[0], "observation_date": key[1]}
        quality["excluded_observations"].append(item)


def deduplicate(rows, keys, source, issues, quality, dpd_key=None):
    groups = defaultdict(list)
    for number, row in enumerate(rows, 2):
        groups[tuple(row.get(k) for k in keys)].append((getattr(row, "source_line", None) or number, row))
    result, duplicates = [], 0
    for key, members in sorted(groups.items(), key=lambda item: str(item[0])):
        duplicates += len(members) - 1
        selected = members[0][1]
        if any(value is None for value in key):
            for number, _ in members:
                issue(issues, source, number, key, None, "VALUE_MISSING", "EXCLUDE")
            exclude_key(quality, source, key)
            if source == "overdue" and key[0] is None:
                quality["overdue_unknown_scope"] = True
            continue
        if len(members) > 1:
            if dpd_key is not None:
                try:
                    values = [parse_dpd(row.get(dpd_key)) for _, row in members]
                    maximum = max(-1 if v is None else v for v in values)
                    winners = [row for (_, row), value in zip(members, values, strict=True)
                               if (-1 if value is None else value) == maximum]
                    selected = winners[0]
                    conflict = any(row != selected for row in winners)
                except ValueError:
                    conflict = True
            else:
                conflict = any(row != selected for _, row in members)
            if conflict and source in {"features", "bki"}:
                selected = SourceRow(selected, line=getattr(selected, "source_line", None))
                for field in selected:
                    field_values = {row.get(field) for _, row in members}
                    if len(field_values) > 1:
                        selected[field] = None
                        for number, _ in members:
                            issue(issues, source, number, key, field,
                                  "DUPLICATE_CONFLICT", "NULL")
                result.append(selected)
                continue
            if conflict:
                for number, _ in members:
                    issue(issues, source, number, key, None, "DUPLICATE_CONFLICT", "EXCLUDE")
                exclude_key(quality, source, key)
                continue
            for number, row in members:
                if row is selected:
                    continue
                issue(issues, source, number, key, None,
                      "DUPLICATE_IDENTICAL" if row == members[0][1] else "DUPLICATE_MAX_DPD",
                      "COLLAPSE")
        result.append(selected)
    return result, duplicates


def retain_linked_facts(tables, catalog, issues, quality):
    app_key = catalog.col("application_id", "applications")
    apps = {r[app_key]: r for r in tables["applications"]}
    loan_key = catalog.col("loan_id")
    loan_app = catalog.col("application_id")
    loans = []
    for number, row in enumerate(tables["loans"], 2):
        number = getattr(row, "source_line", None) or number
        key = (row[loan_key],)
        if row[loan_app] not in apps:
            issue(issues, "loans", number, key, loan_app, "JOIN_MISSING", "EXCLUDE")
            exclude_key(quality, "loans", key)
        else:
            app = apps[row[loan_app]]
            invalid = (
                str(app[catalog.col("decision", "applications")]) != "2"
                or (row.get(catalog.col("customer_id")) is not None
                    and row[catalog.col("customer_id")] != app[catalog.col("customer_id", "applications")])
                or (row.get(catalog.col("origination_date")) is not None
                    and app[catalog.col("application_date", "applications")] > row[catalog.col("origination_date")])
            )
            if invalid:
                issue(issues, "loans", number, key, loan_app, "RELATIONSHIP_INVALID", "EXCLUDE")
                exclude_key(quality, "loans", key)
            else:
                loans.append(row)
    tables["loans"] = loans
    loan_ids = {r[loan_key] for r in loans}
    linked = {r[loan_app] for r in loans}
    quality["unlinked_applications"] = sorted(
        key for key, row in apps.items()
        if str(row[catalog.col("decision", "applications")]) == "2" and key not in linked
    )
    for source in ("monthly", "overdue"):
        field = catalog.col("loan_id", "monthly") if source == "monthly" else loan_key
        kept = []
        for number, row in enumerate(tables[source], 2):
            number = getattr(row, "source_line", None) or number
            if row[field] not in loan_ids:
                if source == "overdue" and row[field] not in {
                    key[0] for key in quality.get("excluded_keys", {}).get("loans", [])
                }:
                    quality["overdue_unknown_scope"] = True
                dependent_key = (row[field], row.get(catalog.col("snapshot_date", "monthly")))
                issue(issues, source, number, dependent_key, field, "JOIN_MISSING", "EXCLUDE")
                exclude_key(quality, source, dependent_key)
            else:
                kept.append(row)
        tables[source] = kept


def decision_code(raw):
    try:
        value = Decimal(str(raw))
        return int(value) if value in (0, 1, 2) else None
    except (InvalidOperation, ValueError):
        return None


def clean_primary(rows, catalog, source, issues, quality):
    table = catalog.tables[source]
    result = []
    for number, original in enumerate(rows, 2):
        number = getattr(original, "source_line", None) or number
        row, invalid = SourceRow(original, line=number), False
        key = tuple(row.get(catalog.col(role, source)) for role in table["key"])
        for role, spec in table["fields"].items():
            field = spec["name"]
            value = row.get(field)
            valid = valid_value(value, spec)
            if valid and value is not None:
                if role == "decision":
                    code = decision_code(value)
                    valid = code is not None
                    if valid:
                        row[field] = str(code)
                elif role in {"original_principal_amount", "original_term_months"}:
                    valid = Decimal(value) > 0
                elif role == "interest_rate":
                    valid = Decimal(value) >= 0
                elif role == "borrower_age":
                    valid = 18 <= Decimal(value) <= 100
            if not valid:
                action = "EXCLUDE" if spec["required"] else "NULL"
                issue(issues, source, number, key, field,
                      "VALUE_MISSING" if value is None else "VALUE_INVALID", action)
                if spec["required"]:
                    invalid = True
                else:
                    row[field] = None
        if invalid:
            exclude_key(quality, source, key)
        else:
            result.append(row)
    return result


def clean_overdue(tables, catalog, issues, quality):
    loan_key, customer = catalog.col("loan_id"), catalog.col("customer_id")
    by_loan = {r[loan_key]: r for r in tables["loans"]}
    indexed: defaultdict[str, list[tuple[date, date | None, int, dict]]] = defaultdict(list)
    masks: defaultdict[str, list[tuple[date | None, date | None]]] = defaultdict(list)
    for key in quality.get("excluded_keys", {}).get("overdue", []):
        if key[0] in by_loan:
            masks[key[0]].append((None, None))
    for number, row in enumerate(tables["overdue"], 2):
        number = getattr(row, "source_line", None) or number
        key, reason = row[loan_key], None
        try:
            start = date.fromisoformat(row[START])
            end = date.fromisoformat(row[END]) if row[END] else None
            if row[customer] != by_loan[key][customer]:
                reason = "CUSTOMER_MISMATCH"
            elif start.isoformat() < by_loan[key][catalog.col("origination_date")]:
                reason = "BEFORE_ORIGINATION"
            elif end is not None and end < start:
                reason = "INVALID_INTERVAL"
        except (ValueError, TypeError):
            reason = "INVALID_INTERVAL"
        if reason:
            issue(issues, "overdue", number, (key, row.get(START)), None, reason, "EXCLUDE")
            exclude_key(quality, "overdue", (key, row.get(START)))
            masks[key].append((None, None))
        else:
            indexed[key].append((start, end, number, row))
    kept = []
    for key, intervals in indexed.items():
        clusters: list[list[tuple[date, date | None, int, dict]]] = []
        for item in sorted(intervals, key=lambda item: item[0]):
            if not clusters:
                clusters.append([item])
                continue
            previous = clusters[-1]
            end = None if any(i[1] is None for i in previous) else max(i[1] for i in previous if i[1] is not None)
            if end is None or item[0] <= end:
                previous.append(item)
            else:
                clusters.append([item])
        for cluster in clusters:
            if len(cluster) == 1:
                kept.append(cluster[0][3])
                continue
            start = min(i[0] for i in cluster)
            end = None if any(i[1] is None for i in cluster) else max(i[1] for i in cluster if i[1] is not None)
            masks[key].append((start, end))
            for _, _, number, row in cluster:
                issue(issues, "overdue", number, (key, row[START]), None,
                      "OVERLAPPING_INTERVALS", "EXCLUDE")
                exclude_key(quality, "overdue", (key, row[START]))
    tables["overdue"] = kept
    observed = []
    for number, row in enumerate(tables["monthly"], 2):
        number = getattr(row, "source_line", None) or number
        key = row[catalog.col("loan_id", "monthly")]
        at = date.fromisoformat(row[catalog.col("snapshot_date", "monthly")])
        if quality.get("overdue_unknown_scope") or any(
            (start is None or start <= at) and (end is None or at <= end)
            for start, end in masks[key]
        ):
            pair = (key, at.isoformat())
            issue(issues, "monthly", number, pair, None, "UNKNOWN_OVERDUE", "EXCLUDE")
            exclude_key(quality, "monthly", pair)
        else:
            observed.append(row)
    tables["monthly"] = observed


def clean_inline_features(rows, catalog, issues):
    """Inline and separate feature sources obey the same point-in-time boundary."""
    app_fields = catalog.tables["applications"]["fields"]
    loan_fields = catalog.tables["loans"]["fields"]
    protected = {spec["name"] for spec in app_fields.values() if spec["required"]}
    protected.update(spec["name"] for role, spec in loan_fields.items() if role not in app_fields)
    for row in rows:
        at = date.fromisoformat(row[catalog.col("application_date", "applications")])
        for timestamp, bureau in (("features_as_of", False), ("bki_as_of", True)):
            if not row.get(timestamp):
                continue
            try:
                future = date.fromisoformat(row[timestamp]) > at
            except ValueError:
                future = True
            if not future:
                continue
            for field in row:
                if field in protected or field in {"features_as_of", "bki_as_of"}:
                    continue
                if field.startswith("bki__") != bureau:
                    continue
                row[field] = None
                issue(issues, "applications", getattr(row, "source_line", None),
                      (row[catalog.col("application_id", "applications")],), field,
                      "FUTURE_FEATURE", "NULL")
    return rows
