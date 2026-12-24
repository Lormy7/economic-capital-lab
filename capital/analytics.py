"""Factor attribution uses authoritative Rust evaluations. Data-driven research is separate."""

from __future__ import annotations
import copy
import math
import random
import time
from itertools import combinations
from . import curves
from .data import LABELS, profile
from .engine import engine

IGNORED = {
    "report_dttm",
    "deal_report_dttm",
    "source_cd",
    "deal_id",
    "id",
    "original",
    "parameters",
    "createdAt",
}
METRICS = {"ec": "Экономический капитал", "npv": "NPV", "nii": "NII"}


def factor_definitions(previous, current, old_curve, new_curve):
    old = {t["deal_id"]: t for t in previous["trades"]}
    new = {t["deal_id"]: t for t in current["trades"]}
    common = sorted(old.keys() & new.keys())
    defs = []
    for key, name, active in [
        ("new", "Новые сделки", bool(new.keys() - old.keys())),
        ("removed", "Выбывшие сделки", bool(old.keys() - new.keys())),
        ("date", "Дата оценки", previous["date"] != current["date"]),
    ]:
        if active:
            defs.append(
                {
                    "key": key,
                    "name": name,
                    "kind": key,
                    "changed": len(new.keys() - old.keys())
                    if key == "new"
                    else len(old.keys() - new.keys())
                    if key == "removed"
                    else 1,
                }
            )
    keys = sorted(
        set(k for ident in common for t in [old[ident], new[ident]] for k in t)
        - IGNORED
    )
    for key in keys:
        changed = [
            ident for ident in common if old[ident].get(key) != new[ident].get(key)
        ]
        if changed:
            ident = changed[0]
            defs.append(
                {
                    "key": key,
                    "name": LABELS.get(key, key),
                    "kind": "trade",
                    "changed": len(changed),
                    "example": {
                        "id": ident,
                        "before": old[ident].get(key),
                        "after": new[ident].get(key),
                    },
                }
            )
    if (
        old_curve.get("scenarios")
        or new_curve.get("scenarios")
        or old_curve.get("buckets")
        or new_curve.get("buckets")
    ):
        a = curves.scenarios(old_curve)
        b = curves.scenarios(new_curve)

        def grid(sets):
            return [
                (
                    s["id"],
                    [(x["end"]) for x in s["buckets"]]
                    if s.get("buckets")
                    else [x["tenor"] for x in s["nodes"]],
                )
                for s in sets
            ]

        if grid(a) == grid(b):
            for si, (sa, sb) in enumerate(zip(a, b)):
                component, field = (
                    ("buckets", "factor") if sa.get("buckets") else ("nodes", "rate")
                )
                for j, (va, vb) in enumerate(zip(sa[component], sb[component])):
                    if abs(va[field] - vb[field]) > 1e-13:
                        term = va.get("end", va.get("tenor"))
                        defs.append(
                            {
                                "key": f"scenario:{si}:{component}:{j}",
                                "name": f"{sa.get('name', sa['id'])} · {'DF корзины до' if field == 'factor' else 'ставка'} {term:g} г.",
                                "kind": "curve_path",
                                "path": ["scenarios", si, component, j, field],
                                "before": va[field],
                                "after": vb[field],
                                "changed": 1,
                            }
                        )
                if sa.get("cpr_multiplier", 1) != sb.get("cpr_multiplier", 1):
                    defs.append(
                        {
                            "key": f"scenario:{si}:cpr",
                            "name": f"{sa.get('name', sa['id'])} · множитель CPR",
                            "kind": "curve_path",
                            "path": ["scenarios", si, "cpr_multiplier"],
                            "before": sa.get("cpr_multiplier", 1),
                            "after": sb.get("cpr_multiplier", 1),
                            "changed": 1,
                        }
                    )
        elif a != b:
            defs.append(
                {
                    "key": "scenario_set",
                    "name": "Изменение структуры сценариев / корзин",
                    "kind": "scenario_set",
                    "changed": 1,
                }
            )
    else:
        tenors = sorted(
            set(n["tenor"] for c in [old_curve, new_curve] for n in c["nodes"])
        )
        for t in tenors:
            a, b = (
                curves.rate(old_curve["nodes"], t),
                curves.rate(new_curve["nodes"], t),
            )
            if abs(a - b) > 1e-13:
                defs.append(
                    {
                        "key": f"curve:{t}",
                        "name": f"Ставка кривой · {t:g} г.",
                        "kind": "curve",
                        "tenor": t,
                        "before": a,
                        "after": b,
                        "changed": 1,
                    }
                )
    ia, ib = previous.get("indicator_curve", []), current.get("indicator_curve", [])
    if ia != ib:
        if ia and ib and [x["tenor"] for x in ia] == [x["tenor"] for x in ib]:
            for j, (a, b) in enumerate(zip(ia, ib)):
                if a["rate"] != b["rate"]:
                    defs.append(
                        {
                            "key": f"indicator:{j}",
                            "name": f"Прогноз индикатора · {a['tenor']:g} г.",
                            "kind": "indicator",
                            "index": j,
                            "before": a["rate"],
                            "after": b["rate"],
                            "changed": 1,
                        }
                    )
        else:
            defs.append(
                {
                    "key": "indicator_set",
                    "name": "Структура прогнозной кривой индикатора",
                    "kind": "indicator_set",
                    "changed": 1,
                }
            )
    return defs


def hybrid(previous, current, old_curve, new_curve, defs, mask):
    chosen = {f["key"] for i, f in enumerate(defs) if mask & (1 << i)}
    old = {t["deal_id"]: t for t in previous["trades"]}
    new = {t["deal_id"]: t for t in current["trades"]}
    trades = []
    for ident in sorted(old.keys() | new.keys()):
        if ident not in old and "new" not in chosen:
            continue
        if ident not in new and "removed" in chosen:
            continue
        a = old.get(ident, new.get(ident))
        b = new.get(ident, old.get(ident))
        tr = dict(a)
        if ident in old and ident in new:
            for f in defs:
                if f["kind"] == "trade" and f["key"] in chosen:
                    key = f["key"]
                    if key in b:
                        tr[key] = b[key]
                    else:
                        tr.pop(key, None)
        trades.append(tr)
    if "scenario_set" in chosen:
        curve = copy.deepcopy(new_curve)
    elif any(f["kind"] == "scenario_set" for f in defs):
        curve = copy.deepcopy(old_curve)
    elif any(c.get("scenarios") or c.get("buckets") for c in [old_curve, new_curve]):
        curve = {
            **copy.deepcopy(old_curve),
            "scenarios": copy.deepcopy(curves.scenarios(old_curve)),
        }
        for f in defs:
            if f["kind"] == "curve_path" and f["key"] in chosen:
                dest = curve
                for k in f["path"][:-1]:
                    dest = dest[k]
                dest[f["path"][-1]] = f["after"]
    else:
        tenors = sorted(
            set(n["tenor"] for c in [old_curve, new_curve] for n in c["nodes"])
        )
        curve = {
            **old_curve,
            "nodes": [
                {
                    "tenor": t,
                    "rate": curves.rate(
                        new_curve["nodes"]
                        if f"curve:{t}" in chosen
                        else old_curve["nodes"],
                        t,
                    ),
                }
                for t in tenors
            ],
        }
    indicator = copy.deepcopy(
        current.get("indicator_curve", [])
        if "indicator_set" in chosen
        else previous.get("indicator_curve", [])
    )
    for f in defs:
        if f["kind"] == "indicator" and f["key"] in chosen:
            indicator[f["index"]]["rate"] = f["after"]
    return {
        "date": current["date"] if "date" in chosen else previous["date"],
        "trades": trades,
        "indicator_curve": indicator,
    }, curve


def analyze(
    previous,
    current,
    old_curve,
    new_curve,
    fixings,
    settings=None,
    target="ec",
    method="shapley",
    orders=32,
    progress=lambda *_: None,
    cancelled=lambda: False,
):
    if target not in METRICS:
        raise ValueError("Метрика:ec,npvилиnii")
    if method not in ["chain", "shapley"]:
        raise ValueError("Метод:chainилиshapley")
    if previous["date"] >= current["date"]:
        raise ValueError("Выберите две разные даты в хронологическом порядке")
    if (
        previous.get("lineage")
        and current.get("lineage")
        and previous["lineage"] != current["lineage"]
    ):
        raise ValueError(
            "Срезы принадлежат разным портфелям. Загрузите согласованную пару."
        )
    start = time.monotonic()
    defs = factor_definitions(previous, current, old_curve, new_curve)
    n = len(defs)
    if n > 500:
        raise ValueError(
            "Изменилось более 500 полей и узлов. Уточните состав факторов и уберите служебные столбцы."
        )
    full = (1 << n) - 1
    cache = {}
    calls = 0

    def evaluate(mask):
        nonlocal calls
        if cancelled():
            raise InterruptedError("Расчёт отменён")
        if mask not in cache:
            snapshot, curve = hybrid(
                previous, current, old_curve, new_curve, defs, mask
            )
            try:
                result = engine.evaluate(
                    snapshot,
                    curves.scenarios(curve, (settings or {}).get("stress")),
                    fixings,
                    settings,
                )
            except ValueError as exc:
                raise ValueError(
                    "Контрфактическое сочетание условий недопустимо: "
                    + str(exc)
                    + ". Отдельный вклад для такого сочетания нельзя считать надёжным."
                ) from exc
            cache[mask] = result
            calls += 1
        return cache[mask][target]

    before = evaluate(0)
    after = evaluate(full)
    delta = after - before
    values = [0.0] * n
    paths = []
    samples = [[] for _ in defs]
    approximate = False
    if method == "chain":
        mask = 0
        last = before
        for i in range(n):
            mask |= 1 << i
            v = evaluate(mask)
            values[i] = v - last
            last = v
            paths.append({"factor": i, "value": v})
            progress((i + 1) / max(1, n) * 0.8, "Цепные подстановки")
    elif n <= 7:
        for mask in range(1 << n):
            evaluate(mask)
            progress((mask + 1) / (1 << n) * 0.8, "Точное разложение Шепли")
        for i in range(n):
            for mask in range(1 << n):
                if mask & (1 << i):
                    continue
                k = mask.bit_count()
                weight = (
                    math.factorial(k) * math.factorial(n - k - 1) / math.factorial(n)
                )
                values[i] += weight * (evaluate(mask | 1 << i) - evaluate(mask))
    else:
        approximate = True
        orders = int(orders)
        if orders not in [16, 32, 64, 128]:
            raise ValueError("Точность Шепли:16,32,64или128порядков")
        rand = random.Random(42)
        order = []
        for iteration in range(orders):
            if iteration % 2 == 0:
                order = list(range(n))
                rand.shuffle(order)
            else:
                order.reverse()
            mask = 0
            last = before
            for i in order:
                mask |= 1 << i
                v = evaluate(mask)
                effect = v - last
                values[i] += effect / orders
                samples[i].append(effect)
                last = v
            progress(
                (iteration + 1) / orders * 0.8,
                f"Шепли:порядок{iteration + 1}из{orders}",
            )
    factors = []
    for i, f in enumerate(defs):
        sample = samples[i]
        # Reverse paths are correlated; show paired-order variability, not a false independent-sample CI.
        pairs = [(sample[j] + sample[j + 1]) / 2 for j in range(0, len(sample) - 1, 2)]
        spread = (
            (sum((x - values[i]) ** 2 for x in pairs) / max(1, len(pairs) - 1)) ** 0.5
            if len(pairs) > 1
            else 0
        )
        factors.append(
            {
                **f,
                "value": values[i],
                "order_variability": spread,
                "description": "Изменение только этого входного признака; совместное влияние распределено выбранным методом.",
            }
        )
    pairs = []
    top = sorted(range(n), key=lambda i: abs(values[i]), reverse=True)[:6]
    for index, (i, j) in enumerate(combinations(top, 2)):
        combined = (
            evaluate((1 << i) | (1 << j)) - evaluate(1 << i) - evaluate(1 << j) + before
        )
        pairs.append(
            {
                "a": defs[i]["name"],
                "b": defs[j]["name"],
                "value": combined,
                "definition": "f(A,B)-f(A)-f(B)+f(начало); совместный эффект относительно начального среза",
            }
        )
        progress(
            0.8 + 0.15 * (index + 1) / max(1, math.comb(len(top), 2)),
            "Проверка взаимодействий",
        )
    chain = []
    mask = 0
    last = before
    for i in range(n):
        mask |= 1 << i
        v = evaluate(mask)
        chain.append(v - last)
        last = v
    result = {
        "target": target,
        "target_name": METRICS[target],
        "method": method,
        "previous_date": previous["date"],
        "current_date": current["date"],
        "before": before,
        "after": after,
        "delta": delta,
        "previous": cache[0],
        "current": cache[full],
        "factors": factors,
        "residual": delta - sum(values),
        "evaluations": calls,
        "approximate": approximate,
        "orders": orders if approximate else 0,
        "interactions": sorted(pairs, key=lambda x: abs(x["value"]), reverse=True),
        "chain_baseline": [
            {"name": defs[i]["name"], "value": v} for i, v in enumerate(chain)
        ],
        "elapsed_seconds": time.monotonic() - start,
        "settings": settings or {},
        "confidence": "Точный расчёт по выбранной модели"
        if not approximate
        else "Оценка Шепли; вариативность вкладов по парным порядкам показана отдельно",
        "limitations": [
            "Контрфактические вклады относятся к расчётной модели и не доказывают причинность в реальном банке.",
            "Точность финансовых правил зависит от выбранных соглашений и сверки с контрольными примерами.",
        ],
    }
    progress(1, "Факторное разложение готово")
    return result


def research(rows, target, progress=lambda *_: None, cancelled=lambda: False):
    """Generic numeric/categorical supervised analysis; does not replace the bank calculator."""
    import numpy as np
    import pandas as pd
    from catboost import CatBoostRegressor, Pool
    from .data import decimal

    info = profile(rows, target)
    if len(rows) < 30:
        return {
            "available": False,
            "reason": "Для исследования зависимостей нужно минимум30строк с целевой метрикой.",
            "profile": info,
        }
    records = []
    targets = []
    for row in rows:
        try:
            value = decimal(row.get(target))
        except (ValueError, TypeError):
            continue
        records.append(row)
        targets.append(value)
    if len(records) < 30 or len(set(targets)) < 3:
        return {
            "available": False,
            "reason": "Недостаточно заполненных и различающихся значений целевой метрики.",
            "profile": info,
        }
    fields = [
        f
        for f in info["fields"]
        if f["usable"]
        and f["key"]
        not in [
            "npv",
            "ec",
            "nii",
            "target",
            "pv",
            "dnpv",
            "payment_amt",
            "principal_payment_amt",
            "interest_payment_amt",
        ]
    ]
    if not fields:
        return {
            "available": False,
            "reason": "Нет изменяющихся входных признаков.",
            "profile": info,
        }
    fields = fields[:60]
    names = [f["key"] for f in fields]
    cats = [f["key"] for f in fields if f["kind"] == "category"]
    x = pd.DataFrame(records).reindex(columns=names)
    for f in fields:
        k = f["key"]
        if k in cats:
            x[k] = x[k].map(lambda v: "(нет)" if v is None or pd.isna(v) else str(v))
        else:
            x[k] = pd.to_numeric(
                x[k].map(
                    lambda v: decimal(v) if v is not None and str(v).strip() else np.nan
                ),
                errors="coerce",
            )
    y = np.array(targets, dtype=float)
    rand = np.random.default_rng(42)
    dates = [str(r.get("report_dttm", r.get("date", ""))) for r in records]
    unique = sorted(set(dates) - {""})
    if len(unique) >= 3:
        cutoff = unique[max(1, int(len(unique) * 0.8))]
        test = np.array([i for i, d in enumerate(dates) if d >= cutoff])
        train = np.array([i for i, d in enumerate(dates) if d < cutoff])
        split = "Последние даты отложены для проверки"
    else:
        ids = [str(r.get("deal_id", i)) for i, r in enumerate(records)]
        groups = sorted(set(ids))
        rand.shuffle(groups)
        test_ids = set(groups[: max(1, int(len(groups) * 0.2))])
        test = np.array([i for i, k in enumerate(ids) if k in test_ids])
        train = np.array([i for i, k in enumerate(ids) if k not in test_ids])
        split = (
            "Отложенные сделки; повторные ID не разделяются между обучением и проверкой"
        )
    if len(train) < 20 or len(test) < 5:
        return {
            "available": False,
            "reason": "Не хватает независимых наблюдений для отложенной проверки.",
            "profile": info,
        }
    train_pool = Pool(x.iloc[train], y[train], cat_features=cats)
    test_pool = Pool(x.iloc[test], y[test], cat_features=cats)
    if cancelled():
        raise InterruptedError("Исследование отменено")
    model = CatBoostRegressor(
        iterations=180,
        depth=4,
        learning_rate=0.07,
        loss_function="RMSE",
        random_seed=42,
        thread_count=2,
        verbose=False,
        allow_writing_files=False,
    )
    model.fit(train_pool)
    pred = model.predict(test_pool)
    progress(0.4, "Проверка нелинейной модели")
    error = float(np.mean(np.abs(pred - y[test])))
    rmse = float(np.sqrt(np.mean((pred - y[test]) ** 2)))
    constant = float(np.mean(np.abs(y[test] - np.mean(y[train]))))
    # Linear baseline: encoding and medians are fitted using training rows only.
    numeric = [k for k in names if k not in cats]
    med = x.iloc[train][numeric].median() if numeric else pd.Series(dtype=float)
    train_num = (
        x.iloc[train][numeric].fillna(med).fillna(0).to_numpy(dtype=float)
        if numeric
        else np.empty((len(train), 0))
    )
    test_num = (
        x.iloc[test][numeric].fillna(med).fillna(0).to_numpy(dtype=float)
        if numeric
        else np.empty((len(test), 0))
    )
    if numeric:
        mean = train_num.mean(axis=0)
        std = train_num.std(axis=0)
        std[std < 1e-12] = 1
        train_num = (train_num - mean) / std
        test_num = (test_num - mean) / std
    if cats:
        encoded = pd.get_dummies(x.iloc[train][cats], dtype=float)
        encoded_test = pd.get_dummies(x.iloc[test][cats], dtype=float).reindex(
            columns=encoded.columns, fill_value=0
        )
        train_num = np.concatenate([train_num, encoded.to_numpy()], axis=1)
        test_num = np.concatenate([test_num, encoded_test.to_numpy()], axis=1)
    a = np.column_stack([np.ones(len(train)), train_num])
    b = np.column_stack([np.ones(len(test)), test_num])
    reg = np.eye(a.shape[1]) * 1e-4
    reg[0, 0] = 0
    beta = np.linalg.solve(a.T @ a + reg, a.T @ y[train])
    linear_mae = float(np.mean(np.abs(b @ beta - y[test])))
    sample_idx = test[: min(120, len(test))]
    pool = Pool(x.iloc[sample_idx], cat_features=cats)
    shap = model.get_feature_importance(pool, type="ShapValues")
    importance = np.abs(shap[:, :-1]).mean(axis=0)
    total = float(importance.sum()) or 1
    global_rows = [
        {
            "key": k,
            "name": LABELS.get(k, k),
            "importance": float(importance[i]),
            "share": float(importance[i] / total),
        }
        for i, k in enumerate(names)
    ]
    # Native SHAP interactions also cover one-hot categorical splits, unlike the
    # split-score Interaction API which can return an empty array in that case.
    pair_values = np.abs(
        model.get_feature_importance(pool, type="ShapInteractionValues")[:, :-1, :-1]
    ).mean(axis=0)
    pair_total = (
        sum(
            float(pair_values[i, j])
            for i in range(len(names))
            for j in range(i + 1, len(names))
        )
        or 1
    )
    interactions = sorted(
        [
            {
                "a": LABELS.get(names[i], names[i]),
                "b": LABELS.get(names[j], names[j]),
                "strength": float(pair_values[i, j]) / pair_total * 100,
                "mean_absolute": float(pair_values[i, j]),
            }
            for i in range(len(names))
            for j in range(i + 1, len(names))
            if pair_values[i, j] > 1e-12
        ],
        key=lambda p: p["strength"],
        reverse=True,
    )[:15]
    stability = []
    for seed in [11, 29]:
        if cancelled():
            raise InterruptedError("Исследование отменено")
        boot = np.random.default_rng(seed).choice(train, len(train), replace=True)
        m = CatBoostRegressor(
            iterations=100,
            depth=4,
            learning_rate=0.08,
            loss_function="RMSE",
            random_seed=seed,
            thread_count=2,
            verbose=False,
            allow_writing_files=False,
        )
        m.fit(Pool(x.iloc[boot], y[boot], cat_features=cats))
        v = np.abs(m.get_feature_importance(pool, type="ShapValues")[:, :-1]).mean(
            axis=0
        )
        corr = (
            float(np.corrcoef(importance, v)[0, 1])
            if np.std(importance) > 0 and np.std(v) > 0
            else 0
        )
        stability.append(corr)
        progress(0.55 + 0.15 * len(stability), "Проверка устойчивости на подвыборках")
    local = []
    for i, idx in enumerate(sample_idx[:20]):
        predicted = float(model.predict(x.iloc[[idx]])[0])
        actual = float(y[idx])
        local.append(
            {
                "row": int(idx),
                "id": str(records[idx].get("deal_id", idx + 1)),
                "actual": actual,
                "prediction": predicted,
                "error": actual - predicted,
                "baseline": float(shap[i, -1]),
                "effects": [
                    {"name": LABELS.get(k, k), "key": k, "value": float(shap[i, j])}
                    for j, k in enumerate(names)
                ],
            }
        )
    responses = []
    for f in sorted(global_rows, key=lambda r: r["importance"], reverse=True)[:3]:
        k = f["key"]
        r = x.iloc[[int(test[0])]].copy()
        values = []
        if k in cats:
            levels = list(x[k].value_counts().index[:6])
        else:
            levels = list(
                np.unique(
                    np.nanquantile(x[k].to_numpy(dtype=float), np.linspace(0, 1, 9))
                )
            )
        for level in levels:
            r[k] = level
            values.append(
                {
                    "x": str(level) if k in cats else float(level),
                    "y": float(model.predict(r)[0]),
                }
            )
        responses.append(
            {
                "name": f["name"],
                "key": k,
                "points": values,
                "kind": "category" if k in cats else "number",
            }
        )
    quality = "Ограниченная"
    if error >= constant:
        quality = "Модель не превосходит постоянный прогноз; объяснения ненадёжны"
    elif error >= linear_mae:
        quality = (
            "Линейная модель точнее; преимущество нелинейной модели не подтверждено"
        )
    elif all(v > 0.6 for v in stability):
        quality = "Модель точнее обеих базовых; важности устойчивы на двух подвыборках"
    progress(1, "Исследование готово")
    return {
        "available": True,
        "target": target,
        "rows": len(records),
        "train_rows": len(train),
        "test_rows": len(test),
        "split": split,
        "mae": error,
        "rmse": rmse,
        "constant_mae": constant,
        "linear_mae": linear_mae,
        "stability": stability,
        "quality": quality,
        "global": sorted(global_rows, key=lambda r: r["importance"], reverse=True),
        "interactions": interactions,
        "local": local,
        "responses": responses,
        "profile": info,
        "limitations": [
            "SHAP здесь объясняет прогноз CatBoost. Разница фактической метрики и прогноза показана как ошибка модели.",
            "Важность и взаимодействия — связи в выбранных данных, не доказательство причинности.",
            "За пределами наблюдавшихся значений и на других портфелях качество не гарантируется.",
        ],
    }
