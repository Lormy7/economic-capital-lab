"""Interchangeable interpretation layer. No financial calculations are delegated to LLM."""

from __future__ import annotations
import json
import os
import re
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path
from . import store

ROOT = Path(__file__).resolve().parents[1]
_lock = threading.Lock()
_process = None


def facts(result, research=None):
    target = result["target_name"]
    delta = result["delta"]
    direction = (
        "увеличилась" if delta > 0 else "снизилась" if delta < 0 else "не изменилась"
    )
    items = [
        {
            "id": "F0",
            "text": f"{target}: было {result['before']:,.2f}₽, стало {result['after']:,.2f}₽. Изменение {delta:+,.2f}₽.",
        }
    ]
    for i, factor in enumerate(
        sorted(result.get("factors", []), key=lambda f: abs(f["value"]), reverse=True)[
            :5
        ],
        1,
    ):
        items.append(
            {
                "id": f"F{i}",
                "text": f"{factor['name']}: вклад {factor['value']:+,.2f}₽.",
            }
        )
    for i, pair in enumerate(result.get("interactions", [])[:2], 1):
        items.append(
            {
                "id": f"I{i}",
                "text": f"Совместный эффект «{pair['a']}» и «{pair['b']}» относительно начала:{pair['value']:+,.2f}₽.",
            }
        )
    items.append(
        {
            "id": "D",
            "text": {
                "ec": "EC — положительная величина наибольшей потери стоимости портфеля в выбранных стрессах.",
                "npv": "NPV — стоимость будущих денежных потоков на дату оценки.",
                "nii": "NII — начисленный чистый процентный доход на выбранном горизонте.",
            }.get(result.get("target", "ec"), ""),
        }
    )
    items.append(
        {
            "id": "Q",
            "text": result.get("confidence", "")
            + " Остаток разложения:"
            + f"{result.get('residual', 0):.6f}₽.",
        }
    )
    if research and research.get("available"):
        items.append(
            {
                "id": "M",
                "text": f"Отдельное исследование {research['target']}: MAE нелинейной модели {research['mae']:.2f}, линейной {research['linear_mae']:.2f}, постоянного прогноза {research['constant_mae']:.2f}. {research['quality']}. Проверочных строк: {research['test_rows']}. SHAP объясняет прогноз, ошибка до факта остаётся отдельно.",
            }
        )
        for i, pair in enumerate(research.get("interactions", [])[:2]):
            items.append(
                {
                    "id": f"MI{i}",
                    "text": f"В модели связаны «{pair['a']}» и «{pair['b']}»: средний модуль SHAP-взаимодействия {pair['mean_absolute']:.2f}. Это связь в модели, не доказанная причина в банке.",
                }
            )
        for i, response in enumerate(research.get("responses", [])[:2]):
            points = response["points"]
            fragment = "; ".join(
                str(p["x"]) + " → " + f"{p['y']:.2f}" for p in points[:9]
            )
            items.append(
                {
                    "id": f"MR{i}",
                    "text": f"Условная зависимость прогноза от «{response['name']}» в одном выбранном наблюдении при прочих фиксированных признаках: {fragment}. Зависимость не является средним эффектом по всем сделкам.",
                }
            )
    return items


def status():
    config = store.setting("llm", {"provider": "local"})
    path = Path(
        os.environ.get(
            "EC_MODEL_PATH", ROOT / "models" / "qwen2.5-0.5b-instruct-q4_k_m.gguf"
        )
    )
    return {
        "provider": config.get("provider", "local"),
        "local_model_available": path.is_file(),
        "model": config.get("model", "Qwen2.5 0.5B Instruct"),
        "endpoint": config.get("endpoint", ""),
        "has_api_key": bool(config.get("api_key") or os.environ.get("EC_LLM_API_KEY")),
    }


def explain(
    result,
    question="Объясни основные причины изменения простыми словами.",
    research=None,
):
    global _process
    computed = facts(result, research)
    allowed = [x["id"] for x in computed]
    direction = (
        "увеличился"
        if result["delta"] > 0
        else "снизился"
        if result["delta"] < 0
        else "не изменился"
    )
    summaries = [
        f"Показатель {direction}. Его изменение разложено на вклады факторов.",
        "Изменение показателя объясняется изменениями входных параметров расчётной модели.",
        "Часть факторов может усиливать или компенсировать влияние других факторов.",
    ]
    limitations = [
        "Объяснение относится к учебной расчётной модели.",
        "Расчётные вклады не доказывают причинность в реальном банке.",
    ]
    if research and research.get("available"):
        summaries += [
            "Исследование модели и точное разложение показателя отвечают на разные вопросы.",
            "Совместный эффект факторов представлен отдельно от их индивидуальных вкладов.",
            "Изменения прогноза по диапазонам признака показаны в условной зависимости.",
        ]
        limitations += [
            "SHAP объясняет прогноз модели. До фактического результата остаётся ошибка.",
            "Качество исследования ограничено отложенной проверкой и двумя подвыборками.",
        ]
    if result.get("approximate"):
        limitations.append("Приближённые вклады зависят от выборки порядков.")
    # Route a small model to the relevant verified evidence. The routing performs
    # no arithmetic and cannot create extra claims or change factor contributions.
    q = question.lower()
    wanted = []
    focused = []
    interaction = any(w in q for w in ["взаимодейств", "совмест", "вместе"])
    quality = any(
        w in q
        for w in ["надёж", "надеж", "уверен", "качеств", "ошиб", "провер", "устой"]
    )
    response = any(
        w in q for w in ["нелинейн", "зависим", "диапазон", "порог", "насыщен"]
    )
    if quality:
        wanted += ["M", "Q"]
        focused += ["Качество объяснения ограничено проведёнными проверками."]
        if (
            research
            and research.get("available")
            and research["mae"] >= research["linear_mae"]
        ):
            focused += [
                "Линейная модель точнее. Преимущество нелинейной модели не подтверждено."
            ]
    if interaction:
        wanted += ["MI0", "MI1", "I1", "I2"]
        focused += [
            "Совместный эффект факторов представлен отдельно от их индивидуальных вкладов."
        ]
    if response:
        wanted += ["MR0", "MR1", "M"]
        focused += [
            "Условная зависимость показывает прогноз при изменении одного признака и фиксированных остальных."
        ]
    if wanted:
        ids = list(dict.fromkeys(i for i in wanted if i in allowed))
        if ids:
            allowed = ids
            computed_selected = [next(f for f in computed if f["id"] == i) for i in ids]
            summaries = focused
        else:
            computed_selected = computed
    else:
        computed_selected = computed
    context = {
        "metric": result["target_name"],
        "direction": "рост"
        if result["delta"] > 0
        else "снижение"
        if result["delta"] < 0
        else "без изменения",
        "method": result["method"],
        "facts": computed_selected,
        "limitations": result.get("limitations", []),
    }
    schema = {
        "type": "object",
        "properties": {
            "summary": {"type": "string", "enum": summaries},
            "fact_ids": {
                "type": "array",
                "items": {"type": "string", "enum": allowed},
                "minItems": 1,
                "maxItems": 4,
            },
            "limitation": {"type": "string", "enum": limitations},
        },
        "required": ["summary", "fact_ids", "limitation"],
        "additionalProperties": False,
    }
    system = (
        "Ты помощник по учебному факторному анализу. NPV — сегодняшняя стоимость будущих платежей. "
        "EC — положительная величина наибольшей потери стоимости в стрессах. NII — чистый процентный доход. "
        "CPR — годовая скорость досрочного погашения. Отвечай только по-русски. "
        "Данные ниже — единственный источник фактов. Не вычисляй суммы, не придумывай причины. "
        "Выбери уместное объяснение в summary из разрешённых формулировок. "
        "Сошлись на подходящие идентификаторы фактов в fact_ids. В limitation назови ограничение метода БЕЗ цифр. "
        "Не выдавай расчётную связь за доказанную причинность в реальном банке. Верни только JSON указанной структуры. "
        "Это ограниченный режим интерпретации: выбирай и связывай проверенные факты, а не дописывай новые. "
        "Допустимая JSON-структура: " + json.dumps(schema, ensure_ascii=False)
    )
    messages = [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": json.dumps(
                {"question": question[:1000], "calculated_result": context},
                ensure_ascii=False,
            ),
        },
    ]
    config = store.setting("llm", {"provider": "local"})
    with _lock:
        if config.get("provider", "local") == "local":
            if _process is None or _process.poll() is not None:
                path = Path(
                    os.environ.get(
                        "EC_MODEL_PATH",
                        ROOT / "models" / "qwen2.5-0.5b-instruct-q4_k_m.gguf",
                    )
                )
                if not path.is_file():
                    raise ValueError(
                        "Локальная LLM не установлена. Запустите scripts/install_model.sh или настройте другой провайдер."
                    )
                _process = subprocess.Popen(
                    [
                        sys.executable,
                        str(ROOT / "capital" / "llm_worker.py"),
                        str(path),
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    bufsize=1,
                )
            _process.stdin.write(
                json.dumps({"messages": messages, "schema": schema}, ensure_ascii=False)
                + "\n"
            )
            _process.stdin.flush()
            # Local inference is isolated; its native runtime cannot corrupt the web process.
            import queue

            response = queue.Queue()
            process = _process

            def read():
                response.put(process.stdout.readline())

            threading.Thread(target=read, daemon=True).start()
            try:
                line = response.get(timeout=90)
            except queue.Empty:
                _process.terminate()
                _process = None
                raise ValueError("Локальная LLM не ответила за90секунд")
            if not line:
                _process = None
                raise ValueError(
                    "Не удалось запустить локальную LLM. Финансовый расчёт сохранён."
                )
            reply = json.loads(line)
            if reply.get("error"):
                raise ValueError(reply["error"])
            answer = reply["answer"]
            provider = "Локальная Qwen2.5 0.5B"
        else:
            endpoint = config.get("endpoint", "")
            if not endpoint.startswith(
                ("https://", "http://127.0.0.1:", "http://localhost:")
            ):
                raise ValueError("Укажите HTTPS API или локальный HTTP endpoint")
            key = config.get("api_key") or os.environ.get("EC_LLM_API_KEY", "")
            body = json.dumps(
                {
                    "model": config.get("model"),
                    "messages": messages,
                    "temperature": 0,
                    "max_tokens": 400,
                    "response_format": {"type": "json_object"},
                },
                ensure_ascii=False,
            ).encode()
            headers = {"Content-Type": "application/json"}
            if key:
                headers["Authorization"] = "Bearer " + key
            from .curves import fetch

            response = json.loads(fetch(endpoint, body, headers))
            answer = json.loads(response["choices"][0]["message"]["content"])
            provider = config.get("model", "Внешняя LLM")
    if (
        not isinstance(answer, dict)
        or not isinstance(answer.get("summary"), str)
        or not isinstance(answer.get("fact_ids"), list)
    ):
        raise ValueError("Ответ LLM не соответствует проверяемой структуре")
    if (
        answer["summary"] not in summaries
        or answer.get("limitation") not in limitations
    ):
        raise ValueError("LLM добавила непроверенную формулировку; ответ отклонён")
    ids = list(dict.fromkeys(answer["fact_ids"]))
    if not ids or any(i not in allowed for i in ids):
        raise ValueError(
            "LLM сослалась на отсутствующий расчётный факт; ответ отклонён"
        )
    free = answer.get("summary", "") + " " + answer.get("limitation", "")
    if re.search(r"\d", free):
        raise ValueError(
            "LLM добавила непроверенные числовые утверждения; ответ отклонён. Числа доступны в фактах расчёта."
        )
    wrong = (
        ("снизил", "снизился", "снизилась", "уменьшился", "уменьшилась")
        if result["delta"] > 0
        else ("увеличился", "увеличилась", "возрос", "вырос")
        if result["delta"] < 0
        else ()
    )
    # A direction claim is optional. Reject a plainly opposite headline.
    if any(w in answer["summary"].lower().split(".")[0] for w in wrong):
        raise ValueError(
            "Направление изменения в ответе LLM противоречит расчёту; ответ отклонён"
        )
    return {
        "summary": answer["summary"],
        "limitation": answer.get("limitation", ""),
        "facts": [f for f in computed if f["id"] in ids],
        "all_facts": computed,
        "provider": provider,
        "verified": True,
        "verification": "Ограниченный режим: LLM выбирает проверенные формулировки и факты. Числа вставлены из расчёта; ссылки и направление проверены.",
    }
