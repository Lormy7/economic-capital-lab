"""Reproducible, linked synthetic snapshots. Generated samples are always labelled."""

from __future__ import annotations
import calendar
import copy
import random
from datetime import date
from .data import month, iso
from .curves import demo, scenarios
from .engine import engine

DEFAULTS = {
    "count": 60,
    "periods": 6,
    "seed": 42,
    "date": "2022-03-31",
    "min_amount": 500000,
    "max_amount": 5000000,
    "min_months": 6,
    "max_months": 120,
    "annuity": 50,
    "equal": 25,
    "floating": 25,
    "liabilities": 15,
    "short": 30,
    "medium": 45,
    "growth": 3,
    "cpr": 5,
    "subsidized": 10,
    "subsidy": 3,
    "coupon_shift": 0,
    "curve_shift": -10,
    "day_count": "ACT/365",
    "next_day_count": "ACT/365",
}


def generate(parameters, fixings, progress=lambda *_: None, cancelled=lambda: False):
    p = {**DEFAULTS, **parameters}
    p["date"] = iso(p["date"])
    for k in ["count", "periods", "seed", "min_months", "max_months"]:
        value = float(p[k])
        if not value.is_integer():
            raise ValueError(k + ": нужно целое число")
        p[k] = int(value)
    if not 1 <= p["count"] <= 5000:
        raise ValueError("Количество сделок:1–5000")
    if not 2 <= p["periods"] <= 24:
        raise ValueError("Количество срезов:2–24")
    if not 1 <= p["min_months"] <= p["max_months"] <= 720:
        raise ValueError("Срок:от1до720месяцев, минимум не больше максимума")
    if not 0 < float(p["min_amount"]) <= float(p["max_amount"]) <= 1e12:
        raise ValueError("Проверьте диапазон сумм")
    for k in [
        "annuity",
        "equal",
        "floating",
        "liabilities",
        "short",
        "medium",
        "subsidized",
    ]:
        p[k] = float(p[k])
        if not 0 <= p[k] <= 100:
            raise ValueError(k + ": доля от0до100%")
    if p["annuity"] + p["equal"] > 100 or p["short"] + p["medium"] > 100:
        raise ValueError("Сумма долей не должна превышать100%")
    for k in ["day_count", "next_day_count"]:
        if p[k] not in ["ACT/360", "ACT/365", "ACT/ACT ISDA"]:
            raise ValueError("Неизвестная база начисления")
    for k, lo, hi in [
        ("cpr", 0, 90),
        ("subsidy", 0, 50),
        ("growth", -50, 100),
        ("coupon_shift", -1000, 1000),
        ("curve_shift", -1000, 1000),
    ]:
        p[k] = float(p[k])
        if not lo <= p[k] <= hi:
            raise ValueError(k + f": диапазон{lo}–{hi}")
    ranges = [
        (p["min_months"], min(24, p["max_months"]), p["short"]),
        (max(25, p["min_months"]), min(60, p["max_months"]), p["medium"]),
        (max(61, p["min_months"]), p["max_months"], 100 - p["short"] - p["medium"]),
    ]
    if any(lo > hi and weight > 0 for lo, hi, weight in ranges):
        raise ValueError("Распределение сроков не соответствует выбранному диапазону")
    rand = random.Random(p["seed"])
    counter = 0

    def one(dt, basis):
        nonlocal counter
        counter += 1
        typ = rand.choices(
            ["ANN", "RGM", "SIMPLE"],
            [p["annuity"], p["equal"], 100 - p["annuity"] - p["equal"]],
        )[0]
        lo, hi, _ = rand.choices(ranges, [r[2] for r in ranges])[0]
        months = rand.randint(lo, hi)
        liability = rand.random() < p["liabilities"] / 100
        floating = rand.random() < p["floating"] / 100
        day = date.fromisoformat(dt)
        eom = day.day == calendar.monthrange(day.year, day.month)[1]
        maturity = month(dt, months)
        if eom:
            m = date.fromisoformat(maturity)
            maturity = date(
                m.year, m.month, calendar.monthrange(m.year, m.month)[1]
            ).isoformat()
        trade = {
            "deal_id": f"EC-{counter:06d}",
            "report_dttm": dt,
            "currency_id": "RUB",
            "discriminator": typ,
            "current_principal_amt": round(
                rand.uniform(float(p["min_amount"]), float(p["max_amount"])), 2
            )
            * (-1 if liability else 1),
            "deal_dttm": dt,
            "maturity_dttm": maturity,
            "rate_type_cd": "FLOAT" if floating else "FIXED",
            "interest_rate": round(
                rand.uniform(0.01, 0.04) if floating else rand.uniform(0.08, 0.17), 6
            ),
            "day_convention_cd": basis,
            "interest_payment_rule_start_dttm": dt,
            "interest_payment_rule_period_cd": "1M",
            "interest_payment_rule_day_num": -1 if eom else day.day,
            "regular_payment_rule_start_dttm": dt,
            "regular_payment_rule_period_cd": "ENDDATE" if typ == "SIMPLE" else "1M",
            "regular_payment_rule_day_num": -1 if eom else day.day,
            "cpr": p["cpr"] / 100 if not liability else 0,
            "annuity_method": "monthly",
        }
        if floating:
            trade.update(
                base_indicator="CBKEY1M",
                repricing_rule_start_dttm=dt,
                repricing_rule_period_cd="1M",
                repricing_rule_day_num=-1 if eom else day.day,
            )
        if not liability and rand.random() < p["subsidized"] / 100:
            trade.update(
                sub_rate_type_cd="FIXED",
                sub_interest_rate=p["subsidy"] / 100,
                sub_payment_rule_start_dttm=dt,
                sub_payment_rule_period_cd="1M",
                sub_payment_rule_day_num=-1 if eom else day.day,
            )
        return trade

    trades = [one(p["date"], p["day_count"]) for _ in range(p["count"])]
    result = []
    original = date.fromisoformat(p["date"])
    end_month = original.day == calendar.monthrange(original.year, original.month)[1]
    for index in range(p["periods"]):
        if cancelled():
            raise InterruptedError("Генерация отменена")
        dt = month(p["date"], index)
        if end_month:
            d = date.fromisoformat(dt)
            dt = date(
                d.year, d.month, calendar.monthrange(d.year, d.month)[1]
            ).isoformat()
        if index:
            prior = result[-1]
            rolled = []
            # Runoff uses the same Rust engine as valuation; no separate synthetic payment formula.
            value = engine.evaluate(
                prior, scenarios(prior["curve"])[:1], fixings, detail=True
            )
            byid = {d["id"]: d for d in value["deals"]}
            for old in prior["trades"]:
                t = copy.deepcopy(old)
                sign = -1 if t["current_principal_amt"] < 0 else 1
                paid = [f for f in byid[t["deal_id"]]["flows"] if f["date"] <= dt]
                if paid:
                    t["current_principal_amt"] = paid[-1]["balance"]
                if abs(t["current_principal_amt"]) < 0.005 or t["maturity_dttm"] <= dt:
                    continue
                t["report_dttm"] = dt
                t["day_convention_cd"] = p["next_day_count"]
                t["interest_rate"] += p["coupon_shift"] / 10000
                # A floating coupon at a new snapshot is fixed using only observations already known.
                t.pop("current_period_interest_rate", None)
                t.pop("current_period_base_indicator_rate", None)
                rolled.append(t)
            change = round(p["count"] * abs(p["growth"]) / 100)
            if p["growth"] < 0:
                rolled = rolled[: max(0, len(rolled) - change)]
            else:
                rolled.extend(one(dt, p["next_day_count"]) for _ in range(change))
            trades = rolled
        curve = demo(dt, index * p["curve_shift"])
        result.append(
            {
                "date": dt,
                "name": f"Синтетический портфель · seed {p['seed']}",
                "source": "Синтетические данные",
                "trades": copy.deepcopy(trades),
                "curve": curve,
                "parameters": p,
                "lineage": f"synthetic-{p['seed']}-{p['date']}",
            }
        )
        progress(
            (index + 1) / p["periods"],
            f"Подготовлен срез {index + 1} из {p['periods']}",
        )
    return result
