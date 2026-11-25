"""Reproducible source facts for local exploration; never precomputed metric answers."""

from __future__ import annotations

import argparse
import calendar
import csv
import io
import random
import zipfile
from datetime import date
from pathlib import Path

from .config import Catalog
from .data import add_month, mob, month


def bundles(catalog=None, count=360, seed=42):
    c = catalog or Catalog()
    apps, loans, monthly = [], [], []
    start = "2024-01-01"
    for i in range(count):
        rng = random.Random(seed * 100000 + i)
        origin = add_month(start, i % 32)
        customer = f"C{i % max(1, count // 2):05d}"
        product = rng.choice(["POS", "Потребительский кредит", "Авто"])
        region = rng.choice(["Москва", "Сибирь", "Урал", "Юг"])
        age = rng.choice([19, 20, 25, 35, 49, 50, 65, None])
        score = rng.choice([390, 480, 500, 570, 640, 650, 710, None])
        salary = rng.choice([0, 25000, 45000, 80000, 150000, None])
        common = dict(
            customer_id=customer,
            product=product,
            region=region,
            borrower_age=age,
            score=score,
            monthly_salary=salary,
        )
        apps.append(dict(application_id=f"A{i:05d}", application_date=origin, decision=2, **common))
        original = rng.choice([50000, 120000, 250000, 600000])
        loans.append(
            dict(
                loan_id=f"L{i:05d}",
                application_id=f"A{i:05d}",
                **common,
                origination_date=origin,
                original_principal_amount=original,
                interest_rate=0.25,
                original_term_months=36,
                channel=rng.choice(["partner", "direct"]),
                sales_point=f"POS-{i % 8}" if product == "POS" else None,
            )
        )
        closed_at = 18 if i % 7 == 0 else None
        dpd = 0
        first_due = date.fromisoformat(add_month(origin, 1))
        for m in range(mob(origin, "2026-09-01") + 1):
            at = add_month(origin, m)
            dt = date.fromisoformat(at)
            end = dt.replace(day=calendar.monthrange(dt.year, dt.month)[1]).isoformat()
            if closed_at is not None and m > closed_at:
                break
            closed = m == closed_at
            risk = 0.08 + (0.18 if score is not None and score < 500 else 0)
            risk += 0.08 if region == "Юг" and at >= "2025-10-01" else 0
            if rng.random() < risk:
                dpd = min(
                    180,
                    dpd + min(calendar.monthrange(dt.year, dt.month)[1], rng.choice([15, 30, 60])),
                )
            elif rng.random() < 0.3:
                dpd = max(0, dpd - 30)
            # Synthetic schedule: first instalment one month after origination.
            dpd = min(dpd, max(0, (date.fromisoformat(end) - first_due).days))
            balance = 0 if closed else round(original * max(0.05, 1 - m / 45), 2)
            monthly.append(
                dict(
                    loan_id=f"L{i:05d}",
                    customer_id=customer,
                    snapshot_date=end,
                    principal_balance=balance,
                    days_past_due=0 if closed else dpd,
                    status=c.data["closed_status"] if closed else c.data["active_status"],
                )
            )
    for i in range(count // 3):
        rng = random.Random(seed + i)
        origin = add_month(start, i % 32)
        apps.append(
            dict(
                application_id=f"R{i:05d}",
                customer_id=f"C{i:05d}",
                application_date=origin,
                decision=i % 2,
                product="POS",
                region="Юг",
                borrower_age=30,
                score=450,
                monthly_salary=35000,
            )
        )

    # Transform all physical names through the catalog, including renamed DECISION.
    def mapped(role, rows):
        return [{c.col(k, role): v for k, v in row.items()} for row in rows]

    def zipped(coverage):
        selected_loans = [r for r in loans if month(r["origination_date"]) <= coverage]
        selected_apps = [r for r in apps if month(r["application_date"]) <= coverage]
        selected_monthly = [r for r in monthly if month(r["snapshot_date"]) <= coverage]
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for role, rows in [
                ("applications", selected_apps),
                ("loans", selected_loans),
                ("monthly", selected_monthly),
            ]:
                text = io.StringIO()
                names = [f["name"] for f in c.tables[role]["fields"].values()]
                writer = csv.DictWriter(text, fieldnames=names)
                writer.writeheader()
                writer.writerows(mapped(role, rows))
                archive.writestr(c.table(role) + ".csv", text.getvalue())
        return buffer.getvalue()

    return {at: zipped(at) for at in ["2026-06-01", "2026-08-01", "2026-09-01"]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="data/local")
    parser.add_argument("--count", type=int, default=360)
    args = parser.parse_args()
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    for at, data in bundles(count=args.count).items():
        path = output / f"portfolio-{at[:7]}.zip"
        path.write_bytes(data)
        print(path)


if __name__ == "__main__":
    main()
