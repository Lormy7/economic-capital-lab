"""One local app: Rust calculator, Python curves/analytics, SQLite, static interface."""

from __future__ import annotations
import base64
import copy
import csv
import io
import json
import mimetypes
import os
import secrets
import threading
import time
import traceback
import urllib.parse
import uuid
from datetime import date
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from capital import analytics, curves, data, generator, llm, store
from capital.engine import engine, DEFAULT_SETTINGS

ROOT = Path(__file__).resolve().parent
TOKEN = secrets.token_urlsafe(32)
PORT = int(os.environ.get("PORT", "4173"))
JOBS = {}
JOB_LOCK = threading.Lock()
PREVIEWS = {}
VERSION = "2.1.0"


def job(kind, fn):
    with JOB_LOCK:
        if any(j["status"] == "running" for j in JOBS.values()):
            raise ValueError("Дождитесь текущего расчёта или отмените его")
        ident = uuid.uuid4().hex
        cancel = threading.Event()
        record = {
            "id": ident,
            "kind": kind,
            "status": "running",
            "progress": 0,
            "message": "Подготовка",
            "started": time.time(),
            "cancel": cancel,
        }
        JOBS[ident] = record

    def progress(value, message):
        with JOB_LOCK:
            record.update(progress=max(0, min(1, float(value))), message=message)
        if cancel.is_set():
            raise InterruptedError("Операция отменена")

    def run():
        try:
            result = fn(progress, cancel.is_set)
            with JOB_LOCK:
                if cancel.is_set():
                    record.update(status="cancelled", message="Операция отменена")
                else:
                    record.update(
                        status="done", progress=1, result=result, message="Готово"
                    )
        except InterruptedError:
            with JOB_LOCK:
                record.update(status="cancelled", message="Операция отменена")
        except Exception as exc:
            with JOB_LOCK:
                record.update(
                    status="error",
                    error=str(exc),
                    message="Не удалось выполнить операцию",
                )
            traceback.print_exc()
        finally:
            record["finished"] = time.time()

    threading.Thread(target=run, daemon=True).start()
    return {"job": ident}


def busy():
    if any(j["status"] == "running" for j in JOBS.values()):
        raise ValueError("Изменения доступны после завершения или отмены расчёта")


def public_job(record):
    return {k: v for k, v in record.items() if k != "cancel"}


def seed():
    store.init()
    market = ROOT / "samples" / "market-history.json"
    if market.is_file() and not store.setting("market_cache_loaded", False):
        for c in json.loads(market.read_text()):
            store.save_curve(c)
        store.set_setting("market_cache_loaded", True)
    if not store.fixings():
        path = ROOT / "samples" / "cbr_history.csv"
        if path.exists():
            rows = [
                {"date": r["date"], "rate": float(r["rate"])}
                for r in csv.DictReader(path.open(), delimiter=";")
            ]
            store.save_fixings(
                rows, "Учебная история КС из файла преподавателя; не онлайн-загрузка"
            )
    if not store.snapshots():
        sets = generator.generate({**generator.DEFAULTS, "count": 30}, store.fixings())
        for s in sets:
            s["curve_id"] = store.save_curve(s["curve"])
        store.save_snapshots(sets)
    if market.is_file():
        records = json.loads(market.read_text())
        available = {
            c["date"] for c in store.curves() if c["source"].startswith("Банк России")
        }
        for dt in {s["date"] for s in store.snapshots()} - available:
            prior = [c for c in records if c["date"] <= dt]
            if (
                prior
                and (
                    date.fromisoformat(dt) - date.fromisoformat(prior[-1]["date"])
                ).days
                <= 7
            ):
                store.save_curve({**prior[-1], "date": dt})


def bootstrap():
    return {
        "version": VERSION,
        "csrf": TOKEN,
        "snapshots": store.snapshots(),
        "curves": store.curves(),
        "settings": store.setting("calculation", DEFAULT_SETTINGS),
        "generator": generator.DEFAULTS,
        "stress": store.setting("stress", curves.PRESETS),
        "labels": data.LABELS,
        "llm": llm.status(),
        "fixings": {
            "count": len(store.fixings()),
            "first": store.fixings()[0] if store.fixings() else None,
            "last": store.fixings()[-1] if store.fixings() else None,
        },
    }


def selected_curve(snapshot, ident=None):
    key = ident or snapshot.get("curve_id")
    if key:
        return store.curve(key)
    if snapshot.get("curve"):
        return snapshot["curve"]
    raise ValueError(
        "Для среза не выбрана кривая. Перейдите в раздел кривых и привяжите данные нужной даты."
    )


def ensure_date(s, c):
    if s["date"] != c["date"]:
        raise ValueError(f"Дата среза{s['date']}не совпадает с датой кривой{c['date']}")


def value(ident, detail=False):
    s = store.snapshot(ident)
    c = selected_curve(s)
    ensure_date(s, c)
    settings = store.setting("calculation", DEFAULT_SETTINGS)
    return engine.evaluate(
        s,
        curves.scenarios(c, store.setting("stress", curves.PRESETS)),
        store.fixings(),
        settings,
        detail,
    )


def save_import(parsed, name, lineage):
    groups = {
        dt: [t for t in parsed["trades"] if t["report_dttm"] == dt]
        for dt in parsed["dates"]
    }
    sets = []
    for dt, trades in groups.items():
        s = {
            "date": dt,
            "name": name,
            "source": "Импорт " + parsed["filename"],
            "lineage": lineage,
            "trades": trades,
            "import_warnings": parsed["warnings"],
            "rejected_rows": parsed["errors"],
        }
        # Never silently attach a synthetic curve to imported deals.
        available = [
            c
            for c in store.curves()
            if c["date"] == dt and not store.curve(c["id"]).get("synthetic")
        ]
        if available:
            s["curve_id"] = available[-1]["id"]
        sets.append(s)
    store.save_snapshots(sets)
    return {
        "snapshots": store.snapshots(),
        "imported": len(parsed["trades"]),
        "rejected": len(parsed["errors"]),
    }


def reference_compare(progress, cancelled):
    raw = (ROOT / "samples" / "teacher" / "input.csv").read_bytes()
    parsed = data.preview(raw, "input.csv")
    s = {"date": parsed["dates"][0], "trades": parsed["trades"]}
    curve = curves.demo(s["date"])
    progress(0.1, "Расчёт контрольных сделок")
    actual = engine.evaluate(
        s, curves.scenarios(curve)[:1], store.fixings(), detail=True
    )
    expected = list(
        csv.DictReader(
            (ROOT / "samples" / "teacher" / "expected.csv").open(encoding="utf-8-sig"),
            delimiter=";",
        )
    )
    groups = {}
    for row in expected:
        if row["payment_type"] not in [
            "interest_payment",
            "principal_payment",
            "close_payment",
            "prepayment",
            "sub_payment",
        ]:
            continue
        key = (row["deal_id"], data.iso(row["payment_dttm"]))
        g = groups.setdefault(
            key, {"interest": 0.0, "principal": 0.0, "prepayment": 0.0, "subsidy": 0.0}
        )
        g["interest"] += float(row.get("intrst_payment_amt") or 0)
        if row["payment_type"] == "prepayment":
            g["prepayment"] += float(row.get("princpl_payment_amt") or 0)
        else:
            g["principal"] += float(row.get("princpl_payment_amt") or 0)
        g["subsidy"] += float(row.get("sub_payment_amt") or 0)
    rows = []
    byid = {t["deal_id"]: t for t in parsed["trades"]}
    for index, d in enumerate(actual["deals"]):
        if cancelled():
            raise InterruptedError()
        own = {}
        for f in d["flows"]:
            g = own.setdefault(
                f["date"],
                dict.fromkeys(["interest", "principal", "prepayment", "subsidy"], 0.0),
            )
            for k in g:
                g[k] += f[k]
        mismatches = []
        maximum = 0.0
        matched = 0
        for dt in sorted(set(own) | {k[1] for k in groups if k[0] == d["id"]}):
            a = own.get(
                dt,
                dict.fromkeys(["interest", "principal", "prepayment", "subsidy"], 0.0),
            )
            b = groups.get((d["id"], dt), dict.fromkeys(a, 0.0))
            difference = max(abs(a[k] - b[k]) for k in a)
            maximum = max(maximum, difference)
            if difference <= 0.0200001:
                matched += 1
            elif len(mismatches) < 4:
                mismatches.append(
                    {
                        "date": dt,
                        "expected": b,
                        "actual": a,
                        "max_difference": difference,
                    }
                )
        source = byid[d["id"]]
        rows.append(
            {
                "id": d["id"],
                "type": source["discriminator"],
                "rate_type": source["rate_type_cd"],
                "max_difference": maximum,
                "passed": maximum <= 0.0200001,
                "matched_dates": matched,
                "examples": mismatches,
                "warnings": d["warnings"],
            }
        )
        progress(0.2 + 0.8 * (index + 1) / len(actual["deals"]), "Сверка дат и сумм")
    report = {
        "input_rows": 60,
        "calculated": len(rows),
        "rejected": parsed["errors"],
        "passed": sum(r["passed"] for r in rows),
        "rows": rows,
        "tolerance": 0.02,
        "scope": "Денежные потоки; в эталонном CSV поля PV пусты.",
        "limitations": [
            "В архиве отсутствует кривая прогнозного CBKEY1M, использованная для меняющихся будущих фиксаций эталона. Учебный режим использует последнюю известную КС.",
            "Числовые behavior_model_params без спецификации модели не превращаются в произвольный CPR.",
            "Контрольный результат не используется как вход калькулятора или таблица ответов.",
        ],
    }
    store.set_setting("reference_report", report)
    return report


def api_post(path, obj):
    if path == "/api/generate":

        def action(progress, cancelled):
            sets = generator.generate(obj, store.fixings(), progress, cancelled)
            if cancelled():
                raise InterruptedError()
            for s in sets:
                s["curve_id"] = store.save_curve(s["curve"])
            store.save_snapshots(sets)
            return {
                "snapshots": store.snapshots(),
                "created": len(sets),
                "ids": [s["date"] for s in sets],
            }

        return job("generate", action)
    if path == "/api/import/preview":
        busy()
        raw = base64.b64decode(obj["content"], validate=True)
        parsed = data.preview(raw, obj["filename"], obj.get("sheet"), obj.get("date"))
        ident = uuid.uuid4().hex
        PREVIEWS[ident] = {"created": time.time(), "data": parsed}
        for key in list(PREVIEWS):
            if time.time() - PREVIEWS[key]["created"] > 1800:
                PREVIEWS.pop(key)
        return {k: v for k, v in parsed.items() if k != "trades"} | {
            "preview": ident,
            "sample": parsed["trades"][:5],
        }
    if path == "/api/import/commit":
        busy()
        entry = PREVIEWS.get(obj["preview"])
        if not entry:
            raise ValueError("Предпросмотр истёк; загрузите файл заново")
        parsed = entry["data"]
        if parsed["errors"] and not obj.get("accept_valid_rows"):
            raise ValueError(
                "В файле есть ошибки. Исправьте строки или явно выберите загрузку только корректных."
            )
        if not parsed["trades"]:
            raise ValueError("Нет корректных строк")
        out = save_import(
            parsed,
            obj.get("name") or "Загруженный портфель",
            obj.get("lineage") or "imported-portfolio",
        )
        PREVIEWS.pop(obj["preview"])
        return out
    if path == "/api/table/preview":
        rows, sheets = data.read_table(
            base64.b64decode(obj["content"], validate=True),
            obj["filename"],
            obj.get("sheet"),
        )
        if len(rows) > 10000:
            raise ValueError("Не более10000строк в исследовании")
        return {"profile": data.profile(rows), "sample": rows[:5], "sheets": sheets}
    if path == "/api/snapshot/edit":
        busy()
        s = store.snapshot(obj["snapshot"])
        index = next(
            (i for i, t in enumerate(s["trades"]) if t["deal_id"] == obj["deal_id"]),
            None,
        )
        if index is None:
            raise ValueError("Сделка не найдена")
        patch = obj["changes"]
        if "deal_id" in patch or "report_dttm" in patch:
            raise ValueError(
                "Номер сделки и дата среза сохраняются при изменении условий"
            )
        s["trades"][index] = data.normalize({**s["trades"][index], **patch})
        store.save_snapshots([s])
        return {"saved": True, "snapshot": s["id"]}
    if path == "/api/calculate":
        request = dict(obj)
        previous = store.snapshot(obj["previous"])
        current = store.snapshot(obj["current"])
        ca = selected_curve(previous)
        cb = selected_curve(current)
        ensure_date(previous, ca)
        ensure_date(current, cb)
        settings = {
            **DEFAULT_SETTINGS,
            **store.setting("calculation", {}),
            "stress": store.setting("stress", curves.PRESETS),
        }
        ident = store.key(
            {
                "request": request,
                "previous": previous,
                "current": current,
                "ca": ca,
                "cb": cb,
                "settings": settings,
                "fixings": store.fixings(),
                "version": VERSION,
            }
        )
        cached = store.run(ident)
        if cached:
            return {"cached": True, "id": ident, "result": cached}

        def action(progress, cancelled):
            result = analytics.analyze(
                previous,
                current,
                ca,
                cb,
                store.fixings(),
                settings,
                obj.get("target", "ec"),
                obj.get("method", "shapley"),
                obj.get("orders", 16),
                progress,
                cancelled,
            )
            if cancelled():
                raise InterruptedError()
            result.update(
                id=ident,
                created=store.now(),
                portfolio=previous.get("lineage", "imported-portfolio"),
                sources={
                    "previous": previous["source"],
                    "current": current["source"],
                    "previous_curve": ca["source"],
                    "current_curve": cb["source"],
                },
            )
            store.save_run(
                ident,
                result,
                {
                    **request,
                    "inputs": {
                        "previous": previous,
                        "current": current,
                        "old_curve": ca,
                        "new_curve": cb,
                        "settings": settings,
                        "fixings": store.fixings(),
                    },
                },
            )
            return result

        return job("calculate", action)
    if path == "/api/research":

        def action(progress, cancelled):
            if obj.get("content"):
                rows, _ = data.read_table(
                    base64.b64decode(obj["content"], validate=True),
                    obj["filename"],
                    obj.get("sheet"),
                )
                target = obj["target"]
            else:
                target = obj.get("target", "npv")
                if target == "ec":
                    return {
                        "available": False,
                        "reason": "Портфельный EC нельзя обучать как сумму рисков отдельных сделок. Для глобального исследования загрузите таблицу с целевой метрикой на уровне портфелей.",
                    }
                rows = []
                selected = obj.get("snapshots") or [s["id"] for s in store.snapshots()]
                if len(selected) > 24:
                    raise ValueError("Для исследования выберите не более24срезов")
                for i, ident in enumerate(selected):
                    if cancelled():
                        raise InterruptedError()
                    s = store.snapshot(ident)
                    v = value(ident)
                    results = {d["id"]: d for d in v["deals"]}
                    for tr in s["trades"]:
                        rows.append(
                            {
                                **tr,
                                "npv": results[tr["deal_id"]]["npv"],
                                "nii": results[tr["deal_id"]]["nii"],
                            }
                        )
                    progress(0.1 * (i + 1) / len(selected), "Подготовка метрик сделок")
            result = analytics.research(rows, target, progress, cancelled)
            if obj.get("run") and store.run(obj["run"]):
                store.set_setting("research:" + obj["run"], result)
            return result

        return job("research", action)
    if path == "/api/timeline":
        selected = obj.get("snapshots", [])
        target = obj.get("target", "ec")
        if target not in analytics.METRICS or not selected or len(selected) > 100:
            raise ValueError("Выберите метрику и от1до100срезов")

        def action(progress, cancelled):
            rows = []
            for i, ident in enumerate(selected):
                if cancelled():
                    raise InterruptedError()
                s = store.snapshot(ident)
                v = value(ident)
                rows.append({"date": s["date"], "value": v[target], "id": ident})
                progress((i + 1) / len(selected), "Расчёт динамики по датам")
            return {"target": target, "rows": sorted(rows, key=lambda r: r["date"])}

        return job("timeline", action)
    if path == "/api/explain":
        result = store.run(obj["run"])
        if not result:
            raise ValueError("Расчёт не найден")
        return job(
            "explain",
            lambda p, c: llm.explain(
                result,
                obj.get("question", "Объясни причины изменения простыми словами."),
                store.setting("research:" + obj["run"]),
            ),
        )
    if path == "/api/curve/import":
        busy()
        rows = curves.import_curves(
            base64.b64decode(obj["content"], validate=True),
            obj["filename"],
            obj.get("sheet"),
        )
        ids = [store.save_curve(c) for c in rows]
        return {"ids": ids, "curves": store.curves()}
    if path == "/api/curve/bind":
        busy()
        s = store.snapshot(obj["snapshot"])
        c = store.curve(obj["curve"])
        ensure_date(s, c)
        if obj.get("indicator"):
            s.update(indicator_curve=c["nodes"], indicator_curve_source=c["source"])
        else:
            s["curve_id"] = obj["curve"]
            s.pop("curve", None)
        store.save_snapshots([s])
        return {"saved": True}
    if path == "/api/curve/edit":
        busy()
        c = store.curve(obj["curve"])
        nodes = obj["nodes"]
        curves.validate(nodes)
        out = {
            "date": c["date"],
            "source": "Пользовательские узлы",
            "synthetic": False,
            "nodes": nodes,
        }
        ident = store.save_curve(out)
        if obj.get("snapshot"):
            s = store.snapshot(obj["snapshot"])
            ensure_date(s, out)
            s["curve_id"] = ident
            s.pop("curve", None)
            store.save_snapshots([s])
        return {"id": ident}
    if path == "/api/moex":
        dates = [data.iso(d) for d in obj.get("dates", [])]
        if not dates or len(dates) > 200:
            raise ValueError("Выберите от1до200дат")

        def action(progress, cancelled):
            loaded = []
            errors = []
            for i, dt in enumerate(sorted(set(dates))):
                if cancelled():
                    raise InterruptedError()
                try:
                    c = curves.moex(dt)
                    loaded.append({"date": dt, "id": store.save_curve(c)})
                except ValueError as exc:
                    errors.append({"date": dt, "message": str(exc)})
                progress((i + 1) / len(set(dates)), f"MOEX:{dt}")
            if not loaded:
                raise ValueError(errors[0]["message"])
            return {"loaded": loaded, "errors": errors}

        return job("moex", action)
    if path == "/api/market-history":

        def action(progress, cancelled):
            end = data.iso(obj["end"])
            start = data.iso(obj.get("start") or data.month(end, -6))
            progress(0.05, "Загрузка опубликованной истории кривой ОФЗ с сайта ЦБ")
            records = curves.cbr_market_history(start, end)
            loaded = []
            for i, c in enumerate(records):
                if cancelled():
                    raise InterruptedError()
                loaded.append({"date": c["date"], "id": store.save_curve(c)})
                progress(
                    0.15 + 0.8 * (i + 1) / len(records), "Сохранение кривых по датам"
                )
            for requested in obj.get("report_dates", []):
                requested = data.iso(requested)
                if any(c["date"] == requested for c in records):
                    continue
                prior = [c for c in records if c["date"] <= requested]
                if prior:
                    c = {**prior[-1], "date": requested}
                    loaded.append({"date": requested, "id": store.save_curve(c)})
            return {
                "loaded": loaded,
                "source": "Банк России",
                "from": records[0]["date"],
                "to": records[-1]["date"],
            }

        return job("market-history", action)
    if path == "/api/fixings/import":
        busy()
        rows, _ = data.read_table(
            base64.b64decode(obj["content"], validate=True),
            obj["filename"],
            obj.get("sheet"),
        )
        values = [
            {"date": data.iso(r["date"]), "rate": data.decimal(r["rate"])} for r in rows
        ]
        if any(abs(r["rate"]) > 2 for r in values):
            raise ValueError("Ключевая ставка задаётся долей:0.08=8%")
        store.save_fixings(values, "Импорт " + obj["filename"])
        return {"count": len(values)}
    if path == "/api/cbr":

        def action(progress, cancelled):
            rows = curves.cbr(obj["start"], obj["end"])
            progress(0.8, "Сохранение истории КС")
            store.save_fixings(rows, "Банк России · KeyRateXML")
            return {"count": len(rows)}

        return job("cbr", action)
    if path == "/api/settings":
        busy()
        if "calculation" in obj:
            s = {**DEFAULT_SETTINGS, **obj["calculation"]}
            if (
                s["projection"] not in ["last_known", "indicator_curve"]
                or s["floating_discount"] not in ["base", "scenario"]
                or s["annuity"] not in ["monthly", "actual"]
            ):
                raise ValueError("Неизвестный режим расчёта")
            if not 1 <= int(s["nii_months"]) <= 120:
                raise ValueError("Горизонт NII:1–120месяцев")
            store.set_setting("calculation", s)
        if "stress" in obj:
            curves.scenarios(curves.demo("2022-08-31"), obj["stress"])
            store.set_setting("stress", obj["stress"])
        if "llm" in obj:
            config = {**store.setting("llm", {}), **obj["llm"]}
            if config.get("provider") not in ["local", "api"]:
                raise ValueError("Неизвестный провайдер LLM")
            store.set_setting("llm", config)
        return bootstrap()
    if path == "/api/reference":
        return job("reference", reference_compare)
    if path == "/api/query":
        return store.query(obj["sql"])
    if path == "/api/run/restore":
        busy()
        inputs = store.run_input(obj["run"]).get("inputs")
        if not inputs:
            raise ValueError("В старом расчёте нет сохранённых входов")
        a, b = inputs["previous"], inputs["current"]
        a["curve_id"] = store.save_curve(inputs["old_curve"])
        b["curve_id"] = store.save_curve(inputs["new_curve"])
        store.save_snapshots([a, b])
        store.set_setting("calculation", inputs["settings"])
        return bootstrap()
    if path == "/api/cancel":
        with JOB_LOCK:
            r = JOBS.get(obj["job"])
            if not r:
                raise ValueError("Задача не найдена")
            r["cancel"].set()
        return {"cancelled": True}
    if path == "/api/project/import":
        busy()
        project = obj["project"]
        snapshots = copy.deepcopy(project.get("snapshots", []))
        if not snapshots or len(snapshots) > 100:
            raise ValueError("В проекте должно быть от1до100срезов")
        for s in snapshots:
            s["date"] = data.iso(s["date"])
            s["trades"] = [data.normalize(t, s["date"]) for t in s["trades"]]
            if len({t["deal_id"] for t in s["trades"]}) != len(s["trades"]):
                raise ValueError("Повторные номера сделок в срезе")
            if any(t["report_dttm"] != s["date"] for t in s["trades"]):
                raise ValueError("Дата сделки не совпадает с датой среза")
            s.setdefault("source", "Импорт проекта")
            s.setdefault("lineage", "imported-portfolio")
            if len(s["trades"]) > 10000:
                raise ValueError("Не более10000сделок в срезе")
            if s.get("curve"):
                curves.validate(s["curve"]["nodes"])
                curves.scenarios(s["curve"])
                ensure_date(s, s["curve"])
            else:
                s.pop("curve_id", None)
        fixings = [
            {"date": data.iso(r["date"]), "rate": data.decimal(r["rate"])}
            for r in project.get("fixings", [])
        ]
        if any(abs(r["rate"]) > 2 for r in fixings):
            raise ValueError("Ставки задаются долями: 0.08 = 8%")
        # All rows are checked before any project data is saved.
        for s in snapshots:
            if s.get("curve"):
                s["curve_id"] = store.save_curve(s["curve"])
        store.save_snapshots(snapshots)
        if fixings:
            store.save_fixings(fixings, "Импорт полного проекта")
        return bootstrap()
    raise ValueError("Неизвестная операция")


class Handler(BaseHTTPRequestHandler):
    server_version = "EconomicCapital/2.0"

    def log_message(self, format, *args):
        pass

    def send(
        self,
        payload,
        status=200,
        content_type="application/json; charset=utf-8",
        filename=None,
    ):
        raw = (
            payload
            if isinstance(payload, bytes)
            else json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
        )
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        if self.path.split("?")[0] in ["/", "/api/bootstrap"]:
            self.send_header(
                "Set-Cookie", f"ec_session={TOKEN}; HttpOnly; SameSite=Strict; Path=/"
            )
        if filename:
            self.send_header(
                "Content-Disposition", f'attachment; filename="{filename}"'
            )
        self.end_headers()
        self.wfile.write(raw)

    def authenticated(self, mutation=False):
        if self.headers.get("Host", "").split(":")[0] not in ["127.0.0.1", "localhost"]:
            return False
        cookies = SimpleCookie(self.headers.get("Cookie", ""))
        if cookies.get("ec_session") is None or not secrets.compare_digest(
            cookies["ec_session"].value, TOKEN
        ):
            return False
        origin = self.headers.get("Origin")
        if origin and origin not in [
            f"http://127.0.0.1:{PORT}",
            f"http://localhost:{PORT}",
        ]:
            return False
        return not mutation or secrets.compare_digest(
            self.headers.get("X-CSRF-Token", ""), TOKEN
        )

    def do_GET(self):
        path, _, query = self.path.partition("?")
        params = urllib.parse.parse_qs(query)
        q = lambda k, default=None: params.get(k, [default])[0]
        try:
            if path == "/api/bootstrap":
                if self.headers.get("Host", "").split(":")[0] not in [
                    "127.0.0.1",
                    "localhost",
                ]:
                    return self.send({"error": "Локальный доступ"}, 403)
                return self.send(bootstrap())
            if path.startswith("/api/") and not self.authenticated():
                return self.send(
                    {"error": "Откройте сайт заново для локальной авторизации"}, 403
                )
            if path == "/api/snapshot":
                s = store.snapshot(q("id"))
                return self.send(s)
            if path == "/api/value":
                return self.send(value(q("id"), q("detail") == "1"))
            if path == "/api/deal":
                s = store.snapshot(q("id"))
                tr = next((t for t in s["trades"] if t["deal_id"] == q("deal")), None)
                if not tr:
                    raise ValueError("Сделка не найдена")
                s["trades"] = [tr]
                c = selected_curve(s)
                ensure_date(s, c)
                v = engine.evaluate(
                    s,
                    curves.scenarios(c, store.setting("stress", curves.PRESETS)),
                    store.fixings(),
                    store.setting("calculation", DEFAULT_SETTINGS),
                    True,
                )
                return self.send({"trade": tr, "valuation": v})
            if path == "/api/curve":
                c = store.curve(q("id"))
                return self.send(
                    {
                        **c,
                        "scenarios": curves.scenarios(
                            c, store.setting("stress", curves.PRESETS)
                        ),
                    }
                )
            if path == "/api/history":
                return self.send({"runs": store.history(), "audit": store.audit_rows()})
            if path == "/api/run":
                r = store.run(q("id"))
                if not r:
                    raise ValueError("Расчёт не найден")
                return self.send(r)
            if path == "/api/job":
                with JOB_LOCK:
                    r = JOBS.get(q("id"))
                    out = public_job(r) if r else None
                if not out:
                    raise ValueError("Задача не найдена")
                return self.send(out)
            if path == "/api/facts":
                r = store.run(q("id"))
                if not r:
                    raise ValueError("Расчёт не найден")
                return self.send({"facts": llm.facts(r)})
            if path == "/api/reference":
                return self.send(store.setting("reference_report", {}))
            if path == "/api/sample":
                name = q("name")
                allowed = {
                    "input.csv": ROOT / "samples" / "teacher" / "input.csv",
                    "expected.csv": ROOT / "samples" / "teacher" / "expected.csv",
                    "key-rate.csv": ROOT / "samples" / "cbr_history.csv",
                }
                if name not in allowed:
                    raise ValueError("Файл не найден")
                return self.send(
                    allowed[name].read_bytes(),
                    content_type="text/csv; charset=utf-8",
                    filename=name,
                )
            if path == "/api/export":
                kind = q("kind", "project")
                fmt = q("format", "csv")
                if kind == "project":
                    sets = []
                    for m in store.snapshots():
                        s = store.snapshot(m["id"])
                        try:
                            s["curve"] = selected_curve(s)
                        except ValueError:
                            pass
                        sets.append(s)
                    return self.send(
                        {
                            "version": VERSION,
                            "snapshots": sets,
                            "fixings": store.fixings(),
                        },
                        filename="economic-capital.json",
                    )
                if kind == "run":
                    return self.send(
                        {
                            "result": store.run(q("id")),
                            "request": store.run_input(q("id")),
                        },
                        filename="economic-capital-run.json",
                    )
                if kind == "trades":
                    rows = store.snapshot(q("id"))["trades"]
                elif kind == "flows":
                    s = store.snapshot(q("id"))
                    s["trades"] = [t for t in s["trades"] if t["deal_id"] == q("deal")]
                    c = selected_curve(s)
                    v = engine.evaluate(
                        s,
                        curves.scenarios(c),
                        store.fixings(),
                        store.setting("calculation", DEFAULT_SETTINGS),
                        True,
                    )
                    rows = [f for d in v["deals"] for f in d["flows"]]
                elif kind == "report":
                    r = store.run(q("id"))
                    if not r:
                        raise ValueError("Расчёт не найден")
                    rows = [
                        {"section": "Итоги", "name": k, "value": r[k], "unit": "RUB"}
                        for k in ["before", "after", "delta", "residual"]
                    ]
                    rows += [
                        {
                            "section": "Факторы",
                            "name": f["name"],
                            "value": f["value"],
                            "unit": "RUB",
                        }
                        for f in r["factors"]
                    ]
                    rows += [
                        {"section": "Источники", "name": k, "value": v, "unit": ""}
                        for k, v in r["sources"].items()
                    ]
                    rows += [
                        {
                            "section": "Сценарии",
                            "name": s["name"],
                            "value": s["dnpv"],
                            "unit": "RUB",
                        }
                        for s in r["current"]["scenarios"]
                    ]
                elif kind == "curves":
                    c = store.curve(q("id"))
                    rows = []
                    for s in curves.scenarios(
                        c, store.setting("stress", curves.PRESETS)
                    ):
                        for i, n in enumerate(s["nodes"]):
                            row = {
                                "date": c["date"],
                                "scenario": s["id"],
                                **n,
                                "source": c["source"],
                            }
                            if s.get("buckets") and i < len(s["buckets"]):
                                row.update(
                                    df=s["buckets"][i]["factor"],
                                    bucket_end=s["buckets"][i]["end"],
                                )
                            rows.append(row)
                else:
                    raise ValueError("Неизвестный вид экспорта")
                if fmt == "xlsx":
                    from openpyxl import Workbook

                    w = Workbook()
                    s = w.active
                    s.title = "Результат"
                    fields = list(dict.fromkeys(k for r in rows for k in r))
                    s.append(fields)
                    for r in rows:
                        s.append(
                            [
                                json.dumps(r.get(k), ensure_ascii=False)
                                if isinstance(r.get(k), (dict, list))
                                else r.get(k)
                                for k in fields
                            ]
                        )
                    b = io.BytesIO()
                    w.save(b)
                    return self.send(
                        b.getvalue(),
                        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        filename=kind + ".xlsx",
                    )
                return self.send(
                    data.csv_text(rows).encode(),
                    content_type="text/csv; charset=utf-8",
                    filename=kind + ".csv",
                )
            if path.startswith("/api/"):
                return self.send({"error": "Операция не найдена"}, 404)
            file = (
                ROOT / "web" / ("index.html" if path == "/" else path.lstrip("/"))
            ).resolve()
            if not file.is_relative_to((ROOT / "web").resolve()) or not file.is_file():
                return self.send({"error": "Не найдено"}, 404)
            return self.send(
                file.read_bytes(),
                content_type=mimetypes.guess_type(file.name)[0]
                or "application/octet-stream",
            )
        except (ValueError, KeyError, TypeError) as exc:
            self.send({"error": str(exc)}, 400)
        except Exception as exc:
            traceback.print_exc()
            self.send({"error": str(exc)}, 500)

    def do_POST(self):
        if not self.authenticated(True):
            return self.send(
                {
                    "error": "Проверка локального доступа не пройдена. Обновите страницу."
                },
                403,
            )
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > 36 * 1024 * 1024:
                return self.send({"error": "Размер запроса:не более36МБ"}, 413)
            obj = json.loads(self.rfile.read(length))
            result = api_post(self.path.split("?")[0], obj)
            self.send(result)
        except (ValueError, KeyError, TypeError) as exc:
            self.send({"error": str(exc)}, 400)
        except Exception as exc:
            traceback.print_exc()
            self.send({"error": str(exc)}, 500)


if __name__ == "__main__":
    seed()
    print(f"Сайт:http://127.0.0.1:{PORT}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
