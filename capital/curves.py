"""Python curve module: real source adapters, explicit synthetic data and stress formulas."""

from __future__ import annotations
import calendar
import io
import json
import math
import ssl
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from collections import defaultdict
from datetime import date, timedelta
from . import store
from .data import decimal, iso, month, read_table

TENORS = [
    1 / 365,
    1 / 12,
    0.25,
    0.5,
    0.75,
    1,
    1.5,
    2,
    3,
    4,
    5,
    6,
    7,
    8,
    9,
    10,
    15,
    20,
    30,
    40,
    60,
]
PRESETS = {
    "parallel": 400.0,
    "short": 500.0,
    "long": 300.0,
    "decay": 4.0,
    "floor": 0.0,
    "steep_short": -0.65,
    "steep_long": 0.9,
    "flat_short": 0.8,
    "flat_long": -0.6,
}
NAMES = {
    "base": "Базовый",
    "up": "Параллельный вверх",
    "down": "Параллельный вниз",
    "steep": "Увеличение наклона",
    "flat": "Уменьшение наклона",
    "short_up": "Короткие ставки вверх",
    "short_down": "Короткие ставки вниз",
    "teacher_stress": "Стресс из Excel",
}


def rate(nodes, t):
    if t <= nodes[0]["tenor"]:
        return nodes[0]["rate"]
    for a, b in zip(nodes, nodes[1:]):
        if t <= b["tenor"]:
            return a["rate"] + (b["rate"] - a["rate"]) * (t - a["tenor"]) / (
                b["tenor"] - a["tenor"]
            )
    return nodes[-1]["rate"]


def discount(curve, t):
    if curve.get("buckets"):
        return next(
            (b["factor"] for b in curve["buckets"] if t <= b["end"] + 1e-10),
            curve["buckets"][-1]["factor"],
        )
    return math.exp(-rate(curve["nodes"], t) * max(0, t))


def validate(nodes):
    if not 2 <= len(nodes) <= 300:
        raise ValueError("Кривая должна содержать от2до300 узлов")
    if any(
        not math.isfinite(n["rate"])
        or abs(n["rate"]) > 10
        or not math.isfinite(n["tenor"])
        or n["tenor"] <= 0
        for n in nodes
    ):
        raise ValueError("Проверьте сроки и ставки узлов")
    if any(a["tenor"] >= b["tenor"] for a, b in zip(nodes, nodes[1:])):
        raise ValueError("Сроки должны строго возрастать без дубликатов")


def scenarios(curve, params=None):
    if curve.get("scenarios"):
        return curve["scenarios"]
    p = {**PRESETS, **(params or {})}
    for key in ["parallel", "short", "long"]:
        if not 0 <= float(p[key]) <= 3000:
            raise ValueError(f"{key}: сдвиг от0до3000б.п.")
    if not 0.1 <= float(p["decay"]) <= 100:
        raise ValueError("Затухание должно быть от0.1до100лет")
    a, b, c = [float(p[k]) / 10000 for k in ["parallel", "short", "long"]]
    result = []
    for ident in NAMES:
        if ident == "teacher_stress":
            continue
        nodes = []
        # Evaluate nonparallel shocks on an explicit tenor grid, even for sparse imports.
        source_nodes = (
            curve["nodes"]
            if ident == "base"
            else [
                {"tenor": t, "rate": rate(curve["nodes"], t)}
                for t in sorted(set(TENORS + [n["tenor"] for n in curve["nodes"]]))
            ]
        )
        for node in source_nodes:
            t = node["tenor"]
            e = math.exp(-t / float(p["decay"]))
            shift = {
                "base": 0,
                "up": a,
                "down": -a,
                "short_up": b * e,
                "short_down": -b * e,
                "steep": float(p["steep_short"]) * b * e
                + float(p["steep_long"]) * c * (1 - e),
                "flat": float(p["flat_short"]) * b * e
                + float(p["flat_long"]) * c * (1 - e),
            }[ident]
            nodes.append(
                {
                    "tenor": t,
                    "rate": node["rate"]
                    if ident == "base"
                    else max(float(p["floor"]), node["rate"] + shift),
                }
            )
        result.append(
            {
                "id": ident,
                "name": NAMES[ident],
                "nodes": nodes,
                "cpr_multiplier": 1.0,
                **(
                    {"buckets": curve["buckets"]}
                    if ident == "base" and curve.get("buckets")
                    else {}
                ),
            }
        )
    return result


def demo(dt, shift_bps=0):
    return {
        "date": dt,
        "source": "Демонстрационная кривая, не MOEX",
        "synthetic": True,
        "nodes": [
            {
                "tenor": t,
                "rate": 0.095 + 0.025 * math.exp(-t / 3) + float(shift_bps) / 10000,
            }
            for t in TENORS
        ],
    }


def fetch(url, body=None, headers=None):
    headers = {
        "User-Agent": "EconomicCapitalCourse/2.0",
        "Accept": "application/json,application/xml,text/xml,*/*",
        **(headers or {}),
    }
    try:
        import truststore

        context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        context = ssl.create_default_context()
    req = urllib.request.Request(url, data=body, headers=headers)
    error = None
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=20, context=context) as response:
                data = response.read(12 * 1024 * 1024 + 1)
                if len(data) > 12 * 1024 * 1024:
                    raise ValueError("Ответ источника слишком большой")
                return data
        except (urllib.error.URLError, TimeoutError, ssl.SSLError) as exc:
            error = exc
            # Retrying a certificate error will not fix trust. Keep TLS checks enabled.
            if (
                "certificate" in str(exc).lower()
                or isinstance(exc, urllib.error.HTTPError)
                and exc.code < 500
            ):
                break
    raise ValueError(
        f"Источник недоступен: {error}. Сохранённые данные не изменены; можно загрузить CSV/Excel."
    ) from error


def moex(dt):
    requested = iso(dt)
    source_date = date.fromisoformat(requested)
    while source_date.weekday() > 4:
        source_date -= timedelta(days=1)
    stamp = source_date.isoformat()
    attempts = []
    for endpoint in ["history/engines/stock/zcyc", "engines/stock/zcyc"]:
        url = f"https://iss.moex.com/iss/{endpoint}.json?" + urllib.parse.urlencode(
            {"date": stamp, "iss.meta": "off"}
        )
        try:
            obj = json.loads(fetch(url))
            nodes = []
            dates = set()
            for name, table in obj.items():
                columns = [str(k).lower() for k in table.get("columns", [])]
                if "period" not in columns or "value" not in columns:
                    continue
                for values in table.get("data", []):
                    row = dict(zip(columns, values))
                    rd = str(row.get("tradedate", row.get("date", "")))[:10]
                    if not rd:
                        continue  # Do not relabel an undated/current curve as historical.
                    if rd != stamp:
                        continue
                    dates.add(rd)
                    if row.get("value") is not None and row.get("period") is not None:
                        nodes.append(
                            {
                                "tenor": float(row["period"]),
                                "rate": float(row["value"]) / 100,
                            }
                        )
            unique = {n["tenor"]: n for n in nodes}
            nodes = sorted(unique.values(), key=lambda n: n["tenor"])
            validate(nodes)
            return {
                "date": requested,
                "source_date": stamp,
                "source": "MOEX ISS",
                "url": url,
                "nodes": nodes,
                "synthetic": False,
                "retrieved_at": store.now(),
                "raw": obj,
            }
        except (ValueError, TypeError, KeyError) as exc:
            attempts.append(str(exc))
    raise ValueError(
        "MOEX не вернула подтверждённую кривую за " + stamp + ". " + attempts[-1]
    )


def cbr(start, end):
    start, end = iso(start), iso(end)
    if start > end:
        raise ValueError("Начало периода позже конца")
    body = (
        """<?xml version="1.0" encoding="utf-8"?>
    <soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>
    <KeyRateXML xmlns="http://web.cbr.ru/"><fromDate>"""
        + start
        + """T00:00:00</fromDate><ToDate>"""
        + end
        + """T23:59:59</ToDate>
    </KeyRateXML></soap:Body></soap:Envelope>"""
    ).encode()
    raw = fetch(
        "https://www.cbr.ru/DailyInfoWebServ/DailyInfo.asmx",
        body,
        {
            "Content-Type": "text/xml; charset=utf-8",
            "SOAPAction": "http://web.cbr.ru/KeyRateXML",
        },
    )
    root = ET.fromstring(raw)
    out = []
    for element in root.iter():
        children = {x.tag.split("}")[-1].lower(): (x.text or "") for x in element}
        d = children.get("dt") or children.get("date")
        v = children.get("rate")
        if d and v:
            out.append({"date": iso(d[:10]), "rate": decimal(v) / 100})
    if not out:
        for element in root.iter():
            if element.text and "<" in element.text:
                try:
                    nested = ET.fromstring(element.text)
                    for row in nested.iter():
                        cells = {x.tag.split("}")[-1].lower(): x.text for x in row}
                        if cells.get("dt") and cells.get("rate"):
                            out.append(
                                {
                                    "date": iso(cells["dt"][:10]),
                                    "rate": decimal(cells["rate"]) / 100,
                                }
                            )
                except ET.ParseError:
                    pass
    if not out:
        raise ValueError("ЦБ не вернул историю ключевой ставки")
    return sorted({r["date"]: r for r in out}.values(), key=lambda r: r["date"])


def cbr_market_history(start, end):
    """Explicit alternative public source, not labelled as a direct MOEX ISS request."""
    start, end = iso(start), iso(end)
    if start > end or (date.fromisoformat(end) - date.fromisoformat(start)).days > 740:
        raise ValueError("История кривых:не более двух лет за один запрос")
    url = "https://www.cbr.ru/hd_base/zcyc_params/?" + urllib.parse.urlencode(
        {
            "UniDbQuery.Posted": "True",
            "UniDbQuery.From": date.fromisoformat(start).strftime("%d.%m.%Y"),
            "UniDbQuery.To": date.fromisoformat(end).strftime("%d.%m.%Y"),
        }
    )
    raw = fetch(url)

    class Rows(HTMLParser):
        def __init__(self):
            super().__init__()
            self.rows = []
            self.row = []
            self.cell = None

        def handle_starttag(self, tag, attrs):
            if tag == "tr":
                self.row = []
            if tag in ["td", "th"]:
                self.cell = []

        def handle_data(self, text):
            if self.cell is not None:
                self.cell.append(text)

        def handle_endtag(self, tag):
            if tag in ["td", "th"] and self.cell is not None:
                self.row.append("".join(self.cell).strip())
                self.cell = None
            if tag == "tr" and self.row:
                self.rows.append(self.row)
                self.row = []

    parser = Rows()
    parser.feed(raw.decode("utf-8-sig"))
    tenors = [0.25, 0.5, 0.75, 1, 2, 3, 5, 7, 10, 15, 20, 30]
    out = []
    for row in parser.rows:
        if len(row) < 13:
            continue
        try:
            dt = iso(row[0])
            if not start <= dt <= end:
                continue
            nodes = [
                {"tenor": t, "rate": decimal(v) / 100}
                for t, v in zip(tenors, row[1:13])
            ]
            validate(nodes)
            out.append(
                {
                    "date": dt,
                    "source": "Банк России · опубликованная кривая ОФЗ",
                    "url": url,
                    "source_date": dt,
                    "synthetic": False,
                    "retrieved_at": store.now(),
                    "nodes": nodes,
                    "precision": "Ставки опубликованы ЦБ с точностью0.01процентного пункта; источник не является прямым ответом ISS.",
                }
            )
        except ValueError:
            continue
    if not out:
        raise ValueError(
            "На странице ЦБ не найдены кривые за запрошенный период. Данные не заменены текущими значениями."
        )
    return sorted({c["date"]: c for c in out}.values(), key=lambda c: c["date"])


def import_curves(raw, filename, sheet=None):
    if filename.lower().endswith(".xlsx"):
        from openpyxl import load_workbook

        book = load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
        if (sheet or "1 сделка") in book.sheetnames:
            s = book[sheet or "1 сделка"]
            dt = iso(s["A3"].value)
            sets = []
            for row, ident in [(9, "base"), (11, "teacher_stress")]:
                nodes = []
                buckets = []
                for column in range(2, 22):
                    t = s.cell(6, column).value
                    factor = s.cell(row, column).value
                    label = s.cell(5, column).value
                    if t is None or factor is None:
                        continue
                    t = decimal(t)
                    factor = decimal(factor)
                    if factor <= 0 or t <= 0:
                        raise ValueError("DF и срок должны быть положительными")
                    code = str(label).lower()
                    unit = code[-1]
                    n = float(code[:-1])
                    end = n / (365 if unit == "d" else 12 if unit == "m" else 1)
                    nodes.append({"tenor": t, "rate": -math.log(factor) / t})
                    buckets.append({"end": end, "factor": factor})
                validate(nodes)
                sets.append(
                    {
                        "id": ident,
                        "name": NAMES[ident],
                        "nodes": nodes,
                        "buckets": buckets,
                    }
                )
            return [
                {
                    "date": dt,
                    "source": "Импорт " + filename + " · лист " + s.title,
                    "synthetic": False,
                    "nodes": sets[0]["nodes"],
                    "buckets": sets[0]["buckets"],
                    "scenarios": sets,
                    "convention": "Прямое применение DF корзины из Excel; не интерполяция ставок",
                }
            ]
    rows, _ = read_table(raw, filename, sheet)
    groups = defaultdict(list)
    for i, r in enumerate(rows, 2):
        if not all(k in r for k in ["date", "tenor"]):
            raise ValueError("Кривые: нужны date;tenor;rate либо date;tenor;df")
        dt = iso(r["date"])
        t = decimal(r["tenor"])
        ident = str(r.get("scenario") or "base")
        if t <= 0:
            raise ValueError(f"Строка{i}: срок должен быть положительным")
        if r.get("df") not in [None, ""]:
            factor = decimal(r["df"])
            if factor <= 0:
                raise ValueError("Дисконт-фактор должен быть положительным")
            value = -math.log(factor) / t
        elif r.get("rate") not in [None, ""]:
            value = decimal(r["rate"])
            factor = math.exp(-value * t)
        else:
            raise ValueError(f"Строка{i}: нет ставки или DF")
        groups[(dt, ident)].append(
            {
                "tenor": t,
                "rate": value,
                **(
                    {"bucket_end": decimal(r["bucket_end"]), "factor": factor}
                    if r.get("bucket_end")
                    else {}
                ),
            }
        )
    result = []
    for dt in sorted(set(k[0] for k in groups)):
        sets = []
        for (day, ident), nodes in groups.items():
            if day != dt:
                continue
            nodes = sorted(nodes, key=lambda n: n["tenor"])
            validate(nodes)
            s = {
                "id": ident,
                "name": NAMES.get(ident, ident),
                "nodes": [{"tenor": n["tenor"], "rate": n["rate"]} for n in nodes],
            }
            if all("bucket_end" in n for n in nodes):
                s["buckets"] = [
                    {"end": n["bucket_end"], "factor": n["factor"]} for n in nodes
                ]
            sets.append(s)
        sets.sort(key=lambda s: s["id"] != "base")
        if not sets or sets[0]["id"] != "base":
            raise ValueError("Для каждой даты нужна базовая кривая scenario=base")
        curve = {
            "date": dt,
            "source": "Импорт " + filename,
            "synthetic": False,
            "nodes": sets[0]["nodes"],
        }
        if len(sets) > 1:
            curve["scenarios"] = sets
        if sets[0].get("buckets"):
            curve["buckets"] = sets[0]["buckets"]
        result.append(curve)
    if not result:
        raise ValueError("Файл кривых пуст")
    return result
