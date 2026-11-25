"""Seeded atomic source facts for offline acceptance and local demonstration.

No expected YAML or scenario outputs are read here. Every snapshot is a valid
ZIP import with applications, funded loans and contiguous monthly observations.
"""

import calendar
import csv
import io
import random
import zipfile
from datetime import date

from portfolio.config import Catalog
from portfolio.data import add_month, mob


def credit_bundle(snapshot="S1", seed=42):
    if snapshot not in {"S0", "S1", "S2"}:
        raise ValueError("Unknown fixture snapshot")
    c = Catalog()
    rng = random.Random(seed)
    apps = []
    loans = []
    monthly = []
    # Four mature comparable vintages plus a MOB1 vintage and a tiny noisy slice.
    for origin in ["2026-01-01", "2026-02-01", "2026-03-01", "2026-04-01", "2026-07-01"]:
        for channel, score, n, new_repeat, partner in [
            ("partner", 525, 400, "new", "P1"),
            ("direct", 525, 400, "new", "D1"),
            ("partner", 650, 400, "repeat", "P1"),
            ("direct", 650, 400, "repeat", "D1"),
            ("noisy", 750, 5, "repeat", "TINY"),
        ]:
            if channel == "partner" and score == 650:
                n = 300 + min(3, int(origin[5:7]) - 1) * 50
            for j in range(n):
                index = len(loans)
                lid = f"L{index:06d}"
                aid = f"A{index:06d}"
                common = {
                    "customer_id": f"C{index:06d}",
                    "product": "cash",
                    "region": "central",
                    "score": score,
                    "borrower_age": 35,
                    "monthly_salary": 50000,
                    "channel": channel,
                    "partner_id": partner,
                    "new_repeat": new_repeat,
                    "policy_version": "v1",
                }
                apps.append(dict(common, application_id=aid, application_date=origin, decision=2))
                loans.append(
                    dict(
                        common,
                        loan_id=lid,
                        application_id=aid,
                        origination_date=origin,
                        original_principal_amount=10000,
                        interest_rate=0.2,
                        original_term_months=24,
                        sales_point=None,
                    )
                )
                risky = channel == "partner" and score == 525
                # The planted group deteriorates by vintage; S0/S2 are replay/backfill variants.
                month_index = int(origin[5:7]) - 1
                fraction = (0.1 + month_index * 0.035) if risky else 0.03
                if channel == "noisy":
                    fraction = 1
                if snapshot == "S0" and risky:
                    fraction = 0.09
                if snapshot == "S2" and risky:
                    fraction = 0.075
                bad = j < int(n * fraction)
                for age in range(
                    mob(
                        origin,
                        {"S0": "2026-08-01", "S1": "2026-09-01", "S2": "2026-10-01"}[snapshot],
                    )
                    + 1
                ):
                    dt = date.fromisoformat(add_month(origin, age))
                    end = dt.replace(day=calendar.monthrange(dt.year, dt.month)[1]).isoformat()
                    early_bad = (risky and origin == "2026-07-01" and j < 100) or (j < 12)
                    dpd = (10 if early_bad else 0) if age == 1 else (35 if bad and age >= 2 else 0)
                    monthly.append(
                        {
                            "loan_id": lid,
                            "customer_id": common["customer_id"],
                            "snapshot_date": end,
                            "principal_balance": 8000,
                            "days_past_due": dpd,
                            "status": c.data["active_status"],
                        }
                    )
            for j in range(100):
                apps.append(
                    dict(
                        common,
                        application_id=f"R{len(apps):06d}",
                        application_date=origin,
                        decision=rng.choice([0, 1]),
                    )
                )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for role, records in [("applications", apps), ("loans", loans), ("monthly", monthly)]:
            text = io.StringIO()
            fields = [v["name"] for v in c.tables[role]["fields"].values()]
            writer = csv.DictWriter(text, fieldnames=fields)
            writer.writeheader()
            writer.writerows({c.col(k, role): v for k, v in row.items()} for row in records)
            archive.writestr(c.table(role) + ".csv", text.getvalue())
    return buf.getvalue()
