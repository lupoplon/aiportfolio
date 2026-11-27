"""Chronological demo imports: stable facts, append-only monthly observations.

Separate from acceptance fixtures: CLI generates files and never opens a user DB.
"""

from __future__ import annotations

import argparse
import calendar
import csv
import io
import json
import random
import zipfile
from datetime import date, timedelta
from pathlib import Path

from .config import Catalog
from .periods import add_month

DATES = ("2026-06-30", "2026-07-31", "2026-08-31", "2026-09-30")
RISK = {
    "2026-02": 0.02,
    "2026-03": 0.03,
    "2026-04": 0.04,
    "2026-05": 0.05,
    "2026-06": 0.06,
    "2026-07": 0.12,
    "2026-08": 0.16,
    "2026-09": 0.04,
}


def _zip(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, value in files.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, value)
    return buffer.getvalue()


def chronological_sources(
    per_group=200, seed=42, catalog=None, *, months=12, start="2025-10-01", anomalies=False
):
    if per_group < 200:
        raise ValueError("Нужно не меньше 200 кредитов на группу и винтаж")
    c = catalog or Catalog()
    apps, loans, observations = [], [], []
    groups = [
        ("partner", "P1", True),
        ("direct", "D1", True),
        ("partner", "P1", False),
        ("direct", "D1", False),
    ]
    for vintage in range(months):
        origin = add_month(start, vintage)
        for group, (channel, partner, low_score) in enumerate(groups):
            risky = channel == "partner" and low_score
            for j in range(per_group):
                ident = f"{origin[:7].replace('-', '')}-{group}-{j:04d}"
                rng = random.Random(seed * 1000000 + vintage * 100000 + group * 10000 + j)
                common = {
                    "customer_id": "C" + ident,
                    "product": "cash",
                    "region": rng.choice(["Москва", "Урал", "Юг"]),
                    "score": 500 + j % 50 if low_score else (700 if anomalies else 600) + j % 100,
                    "borrower_age": rng.choice([25, 35, 45, 55]),
                    "monthly_salary": rng.choice([40000, 60000, 90000]),
                    "channel": channel,
                    "partner_id": partner,
                    "new_repeat": "new" if low_score else "repeat",
                    "policy_version": "v1",
                }
                amount, term = 100000, 24
                if anomalies:
                    common["borrower_age"] = rng.randrange(19, 64)
                    term = rng.choice([12, 24, 36, 48])
                    if group == 1 and j >= 40:
                        # Vary exposure in the comparison population while keeping the
                        # named control cohorts and their reference rates reproducible.
                        amount = rng.choice([14000, 36000, 62000, 98000, 161000, 371000])
                    if group == 2:
                        common["partner_id"] = "P_SCORE"
                    elif group == 3 and 1 <= j <= 10:
                        common["partner_id"] = "P_RARE"
                    elif group == 3 and j == 0 and vintage < 12:
                        common["partner_id"] = "P_TINY"
                apps.append(
                    dict(common, application_id="A" + ident, application_date=origin, decision=2)
                )
                loans.append(
                    dict(
                        common,
                        loan_id="L" + ident,
                        application_id="A" + ident,
                        origination_date=origin,
                        original_principal_amount=amount,
                        interest_rate=0.24,
                        original_term_months=term,
                        sales_point="POS-" + partner if channel == "partner" else None,
                    )
                )
                previous_dpd = 0
                for age in range(months - vintage):
                    at = add_month(origin, age)
                    dt = date.fromisoformat(at)
                    days = calendar.monthrange(dt.year, dt.month)[1]
                    end = dt.replace(day=days)
                    closed = not low_score and channel == "direct" and j % 20 == 0 and age == 10
                    fraction = RISK.get(at[:7], 0.02) if risky else 0.02
                    following = RISK.get(add_month(at, 1)[:7], 0.02) if risky else 0.02
                    desired = (
                        35
                        if j < round(per_group * fraction)
                        else 10
                        if j < round(per_group * following)
                        else 0
                    )
                    if age == 1:
                        early = 0.25 if risky and origin >= "2026-05-01" else 0.04
                        desired = 10 if j < round(per_group * early) else 0
                    if anomalies and common["partner_id"] == "P_SCORE":
                        desired = 35 if j < round(per_group * 0.225) else 0
                    elif anomalies and common["partner_id"] == "P_RARE":
                        desired = 35 if j <= 3 else 0
                    elif anomalies and common["partner_id"] == "P_TINY":
                        desired = 35
                    first_due = date.fromisoformat(add_month(origin, 1))
                    dpd = min(desired, previous_dpd + days, max(0, (end - first_due).days))
                    previous_dpd = dpd
                    observations.append(
                        {
                            "loan_id": "L" + ident,
                            "customer_id": common["customer_id"],
                            "snapshot_date": end.isoformat(),
                            "principal_balance": 0
                            if closed
                            else round(amount * max(0.25, 1 - age / 20), 2),
                            "days_past_due": 0 if closed else dpd,
                            "status": c.data["closed_status"]
                            if closed
                            else c.data["active_status"],
                        }
                    )
                    if closed:
                        break
            # Rejected and approved/unfunded applications support approval analysis.
            for j in range(per_group // 4):
                ident = f"R{vintage:02d}-{group}-{j:04d}"
                apps.append(
                    dict(
                        common,
                        application_id=ident,
                        customer_id="C" + ident,
                        application_date=origin,
                        decision=1 if j % 5 == 0 else 0,
                    )
                )
    result = {}
    for as_of in DATES:
        files = {}
        for role, records, date_field in [
            ("applications", apps, "application_date"),
            ("loans", loans, "origination_date"),
            ("monthly", observations, "snapshot_date"),
        ]:
            text = io.StringIO(newline="")
            fields = [spec["name"] for spec in c.tables[role]["fields"].values()]
            writer = csv.DictWriter(text, fieldnames=fields, lineterminator="\n")
            writer.writeheader()
            writer.writerows(
                {c.col(k, role): v for k, v in r.items()} for r in records if r[date_field] <= as_of
            )
            files[c.table(role) + ".csv"] = text.getvalue().encode("utf-8")
        result[as_of] = files
    return result


def chronological_bundles(per_group=200, seed=42, catalog=None):
    """Legacy in-memory input for existing regression tests, never writes archives."""
    return {
        at: _zip(files) for at, files in chronological_sources(per_group, seed, catalog).items()
    }


def overdue_episodes(monthly):
    """Build actual episodes from the seeded schedule, carrying duration until cure."""
    from collections import defaultdict

    loans = defaultdict(list)
    for row in monthly:
        loans[row["loan_id"]].append(row)
    episodes = []
    for key, rows in sorted(loans.items()):
        current = None
        for row in sorted(rows, key=lambda r: r["snapshot_date"]):
            at = date.fromisoformat(row["snapshot_date"])
            wanted = int(row["days_past_due"])
            if wanted == 0:
                if current is not None:
                    current["overdue_end_date"] = (at - timedelta(days=1)).isoformat()
                    current = None
                continue
            restart = (
                current is not None
                and wanted < 30
                and (at - date.fromisoformat(current["overdue_start_date"])).days + 1 >= 30
            )
            if current is None or restart:
                start = at - timedelta(days=wanted - 1)
                if restart:
                    current["overdue_end_date"] = (start - timedelta(days=2)).isoformat()
                current = {
                    "customer_id": row["customer_id"],
                    "loan_id": key,
                    "overdue_start_date": start.isoformat(),
                    "overdue_end_date": None,
                }
                episodes.append(current)
    return episodes


def source_snapshots(per_group=200, seed=42, *, separate_features=False):
    """One application/credit/feature file plus monthly and overdue journals."""
    import hashlib

    from .customer_demo import COLUMNS, customer_columns, june_facts
    from .preparation import encode_csv

    result = {}
    for at, raw in chronological_sources(
        per_group, seed, months=27, start="2024-07-01", anomalies=True
    ).items():
        tables = {
            k: list(csv.DictReader(io.StringIO(raw[k + ".csv"].decode())))
            for k in ("applications", "loans", "monthly")
        }
        episodes = overdue_episodes(tables["monthly"])
        for row in tables["monthly"]:
            row.pop("days_past_due")
        attributes = [
            "region",
            "score",
            "borrower_age",
            "monthly_salary",
            "channel",
            "partner_id",
            "new_repeat",
            "policy_version",
        ]
        features, bki = [], []
        for app in tables["applications"]:
            key = app["application_id"]
            number = int(hashlib.sha256((str(seed) + key).encode()).hexdigest()[:12], 16)
            feature = {
                "application_id": key,
                "as_of": app["application_date"],
                **{k: app[k] for k in attributes},
                "employment_type": "" if number % 17 == 0 else "salaried",
            }
            if number % 23 == 0:
                feature["monthly_salary"] = ""
            if at in {"2026-07-31", "2026-08-31"}:
                feature["income_verified"] = str(number % 2)
            features.append(feature)
            if number % 13 != 0:
                bki.append(
                    {
                        "application_id": key,
                        "as_of": app["application_date"],
                        "score": str(550 + number % 250),
                        "loan_count": str(number % 8),
                    }
                )
        for kind in ("applications", "loans"):
            for row in tables[kind]:
                for name in attributes:
                    row.pop(name, None)
        june = june_facts(tables["monthly"], episodes)
        by_application = {
            row["application_id"]: (i, row) for i, row in enumerate(tables.pop("loans"), 1)
        }
        enriched = []
        for app, feature in zip(tables["applications"], features, strict=True):
            entry = by_application.get(app["application_id"])
            if entry is None:
                enriched.append(app | dict.fromkeys(COLUMNS))
                continue
            i, loan = entry
            customer = customer_columns(loan, feature, i, seed, june)
            feature["region"] = customer["Регион"]
            enriched.append(app | loan | {"sales_point": customer["Точка продаж"]} | customer)
        tables["applications"] = enriched
        files = {}
        for kind, rows in tables.items():
            fields = list(dict.fromkeys(key for row in rows for key in row))
            files[kind + ".csv"] = encode_csv(rows, fields)
        files["overdue.csv"] = encode_csv(
            episodes, ["customer_id", "loan_id", "overdue_start_date", "overdue_end_date"]
        )
        if separate_features:
            files["features.csv"] = encode_csv(features, list(features[0]))
            files["bki.csv"] = encode_csv(bki, list(bki[0]))
        else:
            by_feature = {row["application_id"]: row for row in features}
            by_bki = {row["application_id"]: row for row in bki}
            combined = []
            for application in tables["applications"]:
                key = application["application_id"]
                feature = by_feature[key]
                bureau = by_bki.get(key, {})
                combined.append(application | {name: value for name, value in feature.items()
                                               if name not in {"application_id", "as_of"}}
                                | {"features_as_of": feature["as_of"], "bki_as_of": bureau.get("as_of")}
                                | {"bki__" + name: value for name, value in bureau.items()
                                   if name not in {"application_id", "as_of"}})
            fields = list(dict.fromkeys(name for row in combined for name in row))
            files["applications.csv"] = encode_csv(combined, fields)
        result[at] = files
    return result


def write_demo(output, per_group=200, seed=42, *, separate_features=False):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "synthetic": True,
        "seed": seed,
        "per_group": per_group,
        "product": "cash",
        "snapshots": [],
    }
    for as_of, files in source_snapshots(per_group, seed, separate_features=separate_features).items():
        folder = output / as_of
        folder.mkdir(parents=True, exist_ok=True)
        counts = {}
        for stale in ("loans.csv", "features.csv", "bki.csv"):
            if stale not in files:
                (folder / stale).unlink(missing_ok=True)
        for name, content in files.items():
            (folder / name).write_bytes(content)
            counts[name[:-4]] = len(list(csv.DictReader(io.StringIO(content.decode()))))
        manifest["snapshots"].append({"folder": as_of, "as_of": as_of, "rows": counts})
        (folder / "README.md").write_text(
            "# Синтетика на " + as_of + "\n\n"
            "Создайте набор в /prepare и загрузите все CSV из этой папки.\n"
            "Это полная история на дату, не только изменения за месяц.\n"
            "Соберите витрину, затем передайте её в анализ.\n"
            "Строк: " + ", ".join(k + "=" + str(v) for k, v in counts.items()) + ".\n"
            "Описание аномалий и последовательности — в ../SYNTHETIC_WALKTHROUGH.md.\n",
            encoding="utf-8",
        )
    for name in ("SYNTHETIC_WALKTHROUGH.md", "SYNTHETIC_CUSTOMER_FIELDS.md", "UPLOAD_FORMAT.md"):
        path = Path(__file__).resolve().parents[2] / "docs" / name
        if path.exists():
            (output / name).write_bytes(path.read_bytes())
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return output


def main():
    parser = argparse.ArgumentParser(
        description="Четыре синтетических состояния портфеля; без загрузки в приложение."
    )
    parser.add_argument("--output", default="data/local/snapshots")
    parser.add_argument("--per-group", type=int, default=200)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--separate-features", action="store_true", help="Вынести обычные и БКИ-признаки в два необязательных файла")
    args = parser.parse_args()
    path = write_demo(args.output, args.per_group, args.seed, separate_features=args.separate_features)
    print("Готово:", path)
    print(
        "Откройте /prepare. Загружайте CSV из папок снимков по порядку: июнь → июль → август → сентябрь."
    )
    print("Инструкция:", path / "SYNTHETIC_WALKTHROUGH.md")


if __name__ == "__main__":
    main()
