"""Generate customer-shaped demo columns from a committed aggregate profile."""

from __future__ import annotations

import json
import random
from datetime import date
from pathlib import Path

PROFILE = json.loads(
    (Path(__file__).parent / "resources/customer_demo_profile.json").read_text(encoding="utf-8")
)
COLUMNS = PROFILE["columns"]
JUNE_END = "2026-06-30"
# An illustrative conversion solely for the demo's BYN display columns.
DEMO_RUB_PER_BYN = 35
UO_YEARS = {"нет УО": 0, "УО до 3 лет": 2, "УО от 3 до 10 лет": 6, "УО свыше 10 лет": 13}


def _band(value, edges, labels):
    return next((label for edge, label in zip(edges, labels) if value < edge), labels[-1])


def _draw(rng, field):
    weights = PROFILE["categories"][field]
    return rng.choices(tuple(weights), weights=tuple(weights.values()))[0]


def _number(rng, field, lower=0, upper=20):
    values = PROFILE["quantiles"][field]
    i = rng.randrange(lower, upper)
    return rng.uniform(values[i], values[i + 1])


def june_facts(monthly, overdue):
    """Return the amount and inclusive DPD at the close of June."""
    end = date.fromisoformat(JUNE_END)
    late = {}
    for item in overdue:
        start = item["overdue_start_date"]
        stop = item["overdue_end_date"]
        if start <= JUNE_END and (stop is None or JUNE_END <= stop):
            late[item["loan_id"]] = (end - date.fromisoformat(start)).days + 1
    result = {
        row["loan_id"]: (0.0, 0)
        for row in monthly
        if row["status"] == "closed" and row["snapshot_date"] < JUNE_END
    }
    result.update(
        {
            row["loan_id"]: (float(row["principal_balance"]), late.get(row["loan_id"], 0))
            for row in monthly
            if row["snapshot_date"] == JUNE_END
        }
    )
    return result


def customer_columns(loan, app, number, seed, june):
    rng = random.Random(f"{seed}:customer-demo:{loan['loan_id']}")
    values = {name: _draw(rng, name) for name in PROFILE["categories"]}
    origin = date.fromisoformat(loan["origination_date"])
    age = int(app["borrower_age"])
    score = int(app["score"])
    partner = app["partner_id"]
    amount = round(float(loan["original_principal_amount"]) / DEMO_RUB_PER_BYN, 2)
    term = int(loan["original_term_months"])
    balance, dpd = june.get(loan["loan_id"], (None, None))
    balance = None if balance is None else round(balance / DEMO_RUB_PER_BYN, 2)
    subproduct = rng.randint(1, 8)
    income = None if rng.random() < 0.008 else round(_number(rng, "Подтвержденный доход"), 2)
    pdn = round(_number(rng, "ПДН"), 1) if values["Флаг ПДН"] == "Да" else None
    rating = "A" if score >= 760 else "B" if score >= 700 else values["Кредитный рейтинг"]
    pd_range = {"A": (0, 6), "B": (3, 10), "C": (6, 14), "D": (10, 17), "E": (14, 20)}
    model_pd = min(1.0, round(_number(rng, "модельный pd", *pd_range[rating]), 4))
    if partner == "P_SCORE":
        # The same latent cohort later has high realised NPL despite a good rating.
        model_pd = round(rng.uniform(0.005, 0.018), 4)
    if app["channel"] == "partner":
        values["Канал"] = "Партнёрский"
    else:
        values["Канал"] = rng.choices(
            ["Отделение", "Онлайн", "Мобильное приложение"], weights=[11770, 10186, 6069]
        )[0]
    if partner in {"P_SCORE", "P_RARE", "P_TINY"}:
        values["Партнер"] = partner
    if rng.random() < (0.55 if partner == "P_SCORE" else 0.18):
        values["Сфера деятельности бакеты"] = "Строительство"
    if origin < date(2026, 7, 1) and partner == "P_RARE":
        values["Альтернативный маршрут"] = "Да"

    values.update(
        {
            "Номер заявки": number,
            "Номер заявкиКод субпродукта": f"{number}-{subproduct}",
            "Дата договора": origin.isoformat(),
            "Поколение": f"{origin.month}{origin.year}",
            "модельный pd": model_pd,
            "Сумма выдачи SUM": amount,
            "Сумма выдачи, тыс. BYN": round(amount / 1000, 5),
            "бакеты сумма выдачи": _band(
                amount,
                [500, 1500, 3000, 10000],
                ["до 0.5 тыс", "0.5-1.5 тыс", "1.5-3 тыс", "3-10 тыс", "свыше 10 тыс"],
            ),
            "бакеты сумма выдачи для POS": "нет",
            "Остаток на 01.07.26": balance,
            "Остаток на 01.07.26 в тыс. BYN": None if balance is None else round(balance / 1000, 5),
            "Длит-ть на 01.07.26": dpd,
            "Бакеты длит-ти просрочки": None
            if dpd is None
            else _band(
                dpd,
                [1, 31, 61, 91],
                ["0", "1-30 дней", "31-60 дней", "61-90 дней", "свыше 90 дней"],
            ),
            "Бакеты длит-ти для антифрода": None
            if dpd is None
            else "1-30 дней"
            if 1 <= dpd <= 30
            else "0",
            "Код субпродукта": subproduct,
            "Продуктовая группа": "Потреб",
            "Наименование продукта": "Кредит наличными",
            "тип кредита для POS": "нет",
            "срок": term,
            "срок для потребов": term,
            "срок для POS": "нет",
            "Наименование продукта схлопнуто": "Кредит наличными",
            "Подтвержденный доход": income,
            "Бакеты подтвержденный доход": None
            if income is None
            else _band(
                income, [500, 1000, 2000], ["до 500", "500-1000", "1000-2000", "свыше 2000"]
            ),
            "Возраст": age,
            "бакеты возраст": _band(
                age, [25, 35, 45, 55], ["до 25", "25-34", "35-44", "45-54", "55+"]
            ),
            "Градация УО": values["бакет УО"],
            "всего УО": UO_YEARS[values["бакет УО"]],
            "ПДН": pdn,
            "Бакет ПДН": None
            if pdn is None
            else _band(pdn, [40.1, 60.1], ["до 40%", "40-60%", "свыше 60%"]),
            "Кредитный рейтинг": rating,
            "Бакеты рейтинг": "A-B"
            if rating in {"A", "B"}
            else "D-E"
            if rating in {"D", "E"}
            else "C",
            "Участие ОРА": "Да" if values["Причина на ОРА"] != "Нет" else "Нет",
            "Флаг ИП от 0824 для POS": "Нет",
            "Пилот Белджи 0%": "Нет",
            "Пилот в авто ИП/самозанятые": "Нет",
        }
    )
    return {column: values[column] for column in COLUMNS}
