"""Import contracts. Preserve source fields; never turn missing required data into zero."""

from __future__ import annotations

import base64
import calendar
import csv
import io
import json
import math
import re
from collections import Counter
from datetime import date, datetime
from typing import Any

NUMERIC = {
    "start_principal_amt",
    "current_principal_amt",
    "interest_rate",
    "base_indicator_rate",
    "current_period_interest_rate",
    "current_period_base_indicator_rate",
    "accrued_interest",
    "coeff_index",
    "cap_limit_interest_rate",
    "floor_limit_interest_rate",
    "sub_interest_rate",
    "sub_coeff_index",
    "sub_cap_limit_interest_rate",
    "sub_floor_limit_interest_rate",
    "cpr",
    "payment",
    "capitalization_flg",
    "interest_payment_rule_day_num",
    "regular_payment_rule_day_num",
    "repricing_rule_day_num",
    "sub_payment_rule_day_num",
    "sub_repricing_rule_day_num",
    "repricing_rule_first_event_flg",
    "sub_repricing_rule_first_event_flg",
    "one_last_payment_flg",
}
DATE_FIELDS = {
    "report_dttm",
    "deal_report_dttm",
    "deal_dttm",
    "value_dttm",
    "maturity_dttm",
    "interest_payment_rule_start_dttm",
    "regular_payment_rule_start_dttm",
    "repricing_rule_start_dttm",
    "sub_payment_rule_start_dttm",
    "sub_repricing_rule_start_dttm",
}
LABELS = {
    "current_principal_amt": "Остаток основного долга",
    "interest_rate": "Купон / маржа",
    "discriminator": "Тип платежей",
    "rate_type_cd": "Тип процентной ставки",
    "day_convention_cd": "База начисления процентов",
    "maturity_dttm": "Дата погашения",
    "deal_dttm": "Дата начала сделки",
    "payment": "Плановый платёж",
    "annuity_method": "Расчёт аннуитета",
    "cpr": "Досрочное погашение CPR",
    "base_indicator_rate": "Зафиксированный базовый индикатор",
    "base_indicator": "Базовый индикатор ставки",
    "coeff_index": "Коэффициент индекса",
    "current_period_interest_rate": "Маржа текущего периода",
    "current_period_base_indicator_rate": "Индикатор текущего периода",
    "accrued_interest": "Накопленные проценты",
    "capitalization_flg": "Капитализация процентов",
    "interest_payment": "Явные даты процентов",
    "principal_payment": "Явные суммы погашения тела",
    "repricing_dttm_rate_schedule_fixed": "Явные фиксации ставки",
    "cap_limit_interest_rate": "Верхняя граница ставки",
    "floor_limit_interest_rate": "Нижняя граница ставки",
    "indicator_lag_cd": "Лаг индикатора",
    "sub_indicator_lag_cd": "Лаг индикатора субсидии",
    "sub_rate_type_cd": "Тип ставки субсидии",
    "sub_interest_rate": "Ставка / маржа субсидии",
    "sub_coeff_index": "Коэффициент индекса субсидии",
    "sub_float_indicator": "Индикатор субсидии",
    "sub_cap_limit_interest_rate": "Верхняя граница субсидии",
    "sub_floor_limit_interest_rate": "Нижняя граница субсидии",
}
for prefix, title in [
    ("interest_payment_rule", "Проценты"),
    ("regular_payment_rule", "Тело долга"),
    ("repricing_rule", "Пересмотр ставки"),
    ("sub_payment_rule", "Выплата субсидии"),
    ("sub_repricing_rule", "Пересмотр субсидии"),
]:
    for suffix, label in [
        ("start_dttm", "начало правила"),
        ("period_cd", "периодичность"),
        ("day_num", "день месяца"),
    ]:
        LABELS[f"{prefix}_{suffix}"] = f"{title}: {label}"


def iso(value: Any) -> str:
    if isinstance(value, (date, datetime)):
        return (
            value.date().isoformat()
            if isinstance(value, datetime)
            else value.isoformat()
        )
    text = str(value).strip()
    for pattern in ("%Y-%m-%d", "%d.%m.%Y", "%Y-%m-%d %H:%M:%S", "%d.%m.%Y %H:%M"):
        try:
            return datetime.strptime(text, pattern).date().isoformat()
        except ValueError:
            pass
    raise ValueError(f"Некорректная дата «{text}»; ожидается ДД.ММ.ГГГГ или ГГГГ-ММ-ДД")


def month(dt: str, offset: int) -> str:
    d = date.fromisoformat(dt)
    index = d.year * 12 + d.month - 1 + offset
    y, m = divmod(index, 12)
    return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1])).isoformat()


def decimal(value: Any) -> float:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        result = float(value)
    else:
        text = str(value).strip().replace("\u00a0", "").replace(" ", "")
        result = float(text.rstrip("%").replace(",", ".")) / (
            100 if text.endswith("%") else 1
        )
    if not math.isfinite(result):
        raise ValueError("Ожидается конечное число")
    return result


def legacy_trade(row: dict, as_of: str) -> dict:
    """Explicit adapter for the previous project format."""
    p = decimal(row["principal"]) * (-1 if row.get("side") == "liability" else 1)
    frequency = int(row.get("frequency", 1))
    start = iso(row.get("interestStart", as_of))
    out = dict(row)
    out.update(
        deal_id=str(row["id"]),
        report_dttm=as_of,
        current_principal_amt=p,
        discriminator={"annuity": "ANN", "equal": "RGM", "bullet": "SIMPLE"}[
            row["paymentType"]
        ],
        currency_id="RUB",
        deal_dttm=start,
        maturity_dttm=iso(row["maturityDate"]),
        rate_type_cd="FLOAT" if row["rateType"] == "floating" else "FIXED",
        interest_rate=row.get("spread", 0)
        if row["rateType"] == "floating"
        else row["rate"],
        current_period_interest_rate=row["rate"]
        if row["rateType"] == "floating"
        else None,
        current_period_base_indicator_rate=0 if row["rateType"] == "floating" else None,
        interest_payment_rule_start_dttm=start,
        regular_payment_rule_start_dttm=start,
        interest_payment_rule_period_cd=f"{frequency}M",
        regular_payment_rule_period_cd="ENDDATE"
        if row["paymentType"] == "bullet"
        else f"{frequency}M",
        day_convention_cd=row.get("dayCount", "ACT/365"),
    )
    next_date = iso(row.get("nextPaymentDate", month(as_of, frequency)))
    out["interest_payment_rule_day_num"] = date.fromisoformat(next_date).day
    out["regular_payment_rule_day_num"] = date.fromisoformat(next_date).day
    if row.get("subsidy"):
        out.update(
            sub_rate_type_cd="FIXED",
            sub_interest_rate=row["subsidy"],
            sub_payment_rule_start_dttm=start,
            sub_payment_rule_period_cd=f"{frequency}M",
        )
    return {k: v for k, v in out.items() if v is not None}


def normalize(row: dict, default_date: str | None = None) -> dict:
    row = {
        str(k).strip().lstrip("\ufeff"): v
        for k, v in row.items()
        if k is not None and str(k).strip()
    }
    row = {
        k: v
        for k, v in row.items()
        if v is not None and str(v).strip() not in ("", "nan", "NaT")
    }
    if "deal_id" not in row and "id" in row and "principal" in row:
        row = legacy_trade(
            row, default_date or iso(row.get("report_dttm", "2022-08-31"))
        )
    if default_date and "report_dttm" not in row:
        row["report_dttm"] = default_date
    for key in [
        "report_dttm",
        "deal_id",
        "discriminator",
        "current_principal_amt",
        "deal_dttm",
        "maturity_dttm",
        "rate_type_cd",
        "interest_rate",
    ]:
        if key not in row:
            raise ValueError(f"Нет обязательного поля {key}")
    row["deal_id"] = str(row["deal_id"]).strip()
    if row["deal_id"].endswith(".0"):
        row["deal_id"] = row["deal_id"][:-2]
    if not row["deal_id"]:
        raise ValueError("Пустой номер сделки")
    for k in DATE_FIELDS.intersection(row):
        row[k] = iso(row[k])
    for k in NUMERIC.intersection(row):
        row[k] = decimal(row[k])
    row["discriminator"] = str(row["discriminator"]).upper()
    row["rate_type_cd"] = str(row["rate_type_cd"]).upper()
    row.setdefault("currency_id", "RUB")
    row.setdefault("day_convention_cd", "ACT/365")
    if row["day_convention_cd"] == "ACT/ACT":
        row["day_convention_cd"] = "ACT/ACT ISDA"
    row.setdefault("cpr", 0.0)
    if row["discriminator"] not in ["ANN", "RGM", "SIMPLE"]:
        raise ValueError(f"Неизвестный тип платежей {row['discriminator']}")
    if row["rate_type_cd"] not in ["FIXED", "FLOAT"]:
        raise ValueError("Тип ставки: FIXED или FLOAT")
    if row["day_convention_cd"] not in [
        "ACT/360",
        "ACT/365",
        "ACT/ACT",
        "ACT/ACT ISDA",
    ]:
        raise ValueError(f"Неизвестная база {row['day_convention_cd']}")
    if row["currency_id"] != "RUB":
        raise ValueError(
            "Для нерублёвой сделки требуется отдельная валютная кривая; прототип поддерживает RUB"
        )
    if not 0 <= row["cpr"] <= 1:
        raise ValueError("CPR задаётся долей от 0 до 1")
    if abs(row["interest_rate"]) > 2:
        raise ValueError("Ставки задаются долями: 0.15 означает 15%, проверьте единицы")
    if row["maturity_dttm"] <= row["deal_dttm"]:
        raise ValueError("Дата погашения должна быть позже начала сделки")
    for prefix in ["", "sub_"]:
        lo, hi = (
            row.get(prefix + "floor_limit_interest_rate"),
            row.get(prefix + "cap_limit_interest_rate"),
        )
        if lo is not None and hi is not None and lo > hi:
            raise ValueError(
                f"{prefix}floor_limit_interest_rate выше cap_limit_interest_rate"
            )
    for k, v in row.items():
        if (
            k.endswith("_period_cd")
            and v
            and not re.fullmatch(r"(?:[1-9]\d*[DMWY]|ENDDATE)", str(v))
        ):
            raise ValueError(f"{k}: неизвестный период {v}")
    return row


def decode(raw: bytes) -> str:
    for encoding in ["utf-8-sig", "utf-16", "cp1251"]:
        try:
            return raw.decode(encoding)
        except UnicodeError:
            pass
    raise ValueError("Не удалось определить кодировку файла")


def read_table(
    raw: bytes, filename: str, sheet: str | None = None
) -> tuple[list[dict], list[str]]:
    if len(raw) > 25 * 1024 * 1024:
        raise ValueError("Максимальный размер файла — 25 МБ")
    if filename.lower().endswith(".xlsx"):
        from openpyxl import load_workbook

        book = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        candidates = [
            s.title for s in book if s.title in ["Тестовые сделки", "Тестовый портфель"]
        ]
        name = sheet or (candidates[0] if candidates else book.sheetnames[0])
        if name not in book.sheetnames:
            raise ValueError(
                "Нет такого листа. Доступны: " + ", ".join(book.sheetnames)
            )
        source = iter(book[name].iter_rows(values_only=True))
        headers = [str(x).strip() if x is not None else "" for x in next(source)]
        rows = [
            dict(zip(headers, line))
            for line in source
            if any(x is not None for x in line)
        ]
        return rows, book.sheetnames
    if filename.lower().endswith(".json"):
        obj = json.loads(decode(raw))
        if isinstance(obj, list):
            return obj, []
        if isinstance(obj, dict) and "rows" in obj:
            return obj["rows"], []
        raise ValueError(
            "Для таблицы JSON ожидается массив строк; полный проект загружается отдельно"
        )
    text = decode(raw)
    first = text.splitlines()[0] if text.strip() else ""
    sep = ";" if first.count(";") >= first.count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=sep)
    if len(set(reader.fieldnames or [])) != len(reader.fieldnames or []):
        raise ValueError("Повторные названия столбцов")
    rows = list(reader)
    if any(None in r for r in rows):
        raise ValueError("Количество значений не соответствует заголовку CSV")
    return rows, []


def preview(
    raw: bytes, filename: str, sheet: str | None = None, default_date: str | None = None
) -> dict:
    rows, sheets = read_table(raw, filename, sheet)
    if len(rows) > 10000:
        raise ValueError("Не более 10 000 сделок в одной загрузке")
    trades, errors, skipped = [], [], []
    seen = set()
    for i, row in enumerate(rows, 2):
        # Teacher workbooks have a dedicated second explanatory row.
        if str(row.get("deal_id", "")).strip() == "Номер сделки":
            skipped.append(i)
            continue
        try:
            tr = normalize(row, default_date)
            key = (tr["report_dttm"], tr["deal_id"])
            if key in seen:
                raise ValueError("Повторный номер сделки внутри среза")
            seen.add(key)
            trades.append(tr)
        except (ValueError, KeyError, TypeError) as e:
            errors.append(
                {"row": i, "deal_id": str(row.get("deal_id", "")), "message": str(e)}
            )
    dates = sorted(set(t["report_dttm"] for t in trades))
    warnings = []
    unknown_behavior = sum(
        bool(t.get("behavior_model_params")) and not t.get("cpr") for t in trades
    )
    if unknown_behavior:
        warnings.append(
            f"{unknown_behavior} сделок содержат параметры внешней модели поведения без явного CPR. Нужна спецификация этой модели; параметры не подменены произвольным CPR."
        )
    return {
        "ok": not errors and bool(trades),
        "filename": filename,
        "count": len(trades),
        "dates": dates,
        "gross": sum(abs(t["current_principal_amt"]) for t in trades),
        "types": dict(Counter(t["discriminator"] for t in trades)),
        "sheets": sheets,
        "errors": errors,
        "warnings": warnings,
        "skipped_description_rows": skipped,
        "trades": trades,
        "columns": list(rows[0]) if rows else [],
    }


def csv_text(rows: list[dict], fields: list[str] | None = None) -> str:
    fields = fields or list(dict.fromkeys(k for r in rows for k in r))
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fields, delimiter=";", extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(
            {
                k: json.dumps(v, ensure_ascii=False)
                if isinstance(v, (list, dict))
                else v
                for k, v in row.items()
            }
        )
    return "\ufeff" + buf.getvalue()


def profile(rows: list[dict], target: str | None = None) -> dict:
    columns = list(dict.fromkeys(k for row in rows for k in row))
    fields = []
    for k in columns:
        values = [r.get(k) for r in rows]
        populated = [x for x in values if x is not None and str(x).strip() != ""]
        numeric = []
        for value in populated:
            try:
                numeric.append(decimal(value))
            except (ValueError, TypeError):
                pass
        is_number = bool(populated) and len(numeric) == len(populated)
        unique = len(set(str(v) for v in populated))
        identifier = k.lower() in ["id", "deal_id", "original_deal_id"] or (
            k.lower().endswith("_id") and unique >= len(rows) * 0.8
        )
        field = {
            "key": k,
            "name": LABELS.get(k, k),
            "kind": "number" if is_number else "category",
            "missing": len(rows) - len(populated),
            "unique": unique,
            "usable": unique > 1 and not identifier and k != target,
            "reason": "Идентификатор"
            if identifier
            else "Постоянное поле"
            if unique <= 1
            else "",
        }
        if is_number:
            ordered = sorted(numeric)
            q1, q3 = ordered[len(ordered) // 4], ordered[3 * len(ordered) // 4]
            span = q3 - q1
            field.update(
                min=min(numeric),
                max=max(numeric),
                outliers=sum(
                    x < q1 - 1.5 * span or x > q3 + 1.5 * span for x in numeric
                )
                if span
                else 0,
            )
        fields.append(field)
    return {"rows": len(rows), "fields": fields, "target": target}
