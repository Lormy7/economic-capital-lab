# Контракты модулей

Rust — отдельный процесс. Одна строка JSON на входе, одна строка JSON на выходе. Пример запуска:

```sh
bin/ec-calculator < samples/cli-request.json
```

Корень запроса: `as_of`, `trades`, `scenarios`, `fixings`, `settings`. В `scenarios` первой должна быть кривая с `id=base`; остальные ID уникальны. Узел: `{tenor: годы, rate: непрерывная годовая ставка в долях}`. Необязательные `buckets`: `{end: верхняя граница в годах, factor: DF}`. При наличии корзин они имеют приоритет над интерполяцией ставок. `cpr_multiplier` позволяет внешнему модулю передать отдельный сценарий поведения.

`settings`: `projection=last_known|indicator_curve`, `floating_discount=base|scenario`, `annuity=monthly|actual`, `nii_months=1..120`, `parallelism=1..8`, `detail=true|false`. При `indicator_curve` нужна соответствующая прогнозная кривая в корне запроса. Она не принимается за рыночную дисконтную кривую автоматически.

Ответ: `ok`, `engine=Rust`, `version`, `npv`, `nii`, `ec`, `worst_dnpv`, `worst`, `scenarios`, `deals`. В подробном режиме каждая сделка содержит `flows`: даты, тип, база, дни, доля года, тело, проценты, досрочное погашение, субсидия, остаток, DF, PV. Ошибка — `ok=false` и `error`/`errors`; неполный портфель не выдаётся как успешный.

Python-код вызывает `capital.engine.engine.evaluate(snapshot, scenarios, fixings, settings, detail)`. Это единственная точка финансовой оценки для генератора, интерфейса и факторного анализа.

## Локальный HTTP

`GET /api/bootstrap` возвращает версию, срезы, источники, настройки и CSRF. Для остальных API используется cookie локальной сессии, для POST — также заголовок `X-CSRF-Token`. Сервер слушает только `127.0.0.1`. Внешний доступ не предусмотрен.

| Метод / путь | Назначение |
|---|---|
| `POST /api/import/preview` | `{filename, content:base64, sheet?}`; проверка и ID предпросмотра |
| `POST /api/import/commit` | `{preview, name, lineage, accept_valid_rows}`; явное сохранение |
| `POST /api/generate` | Параметры генератора; ответ `{job}` |
| `GET /api/snapshot?id=…` | Исходный срез |
| `GET /api/value?id=…` | Оценка среза |
| `GET /api/deal?id=…&deal=…` | Подробные потоки сделки |
| `POST /api/snapshot/edit` | `{snapshot, deal_id, changes}`; валидация перед записью |
| `POST /api/curve/import` | CSV/XLSX в base64 |
| `POST /api/curve/bind` | `{snapshot, curve, indicator?}`; совпадение дат обязательно |
| `POST /api/moex` | `{dates:[…]}`; загрузка ISS с проверкой дат |
| `POST /api/market-history` | `{end, start?, report_dates?}`; опубликованные кривые ЦБ |
| `POST /api/cbr` | `{start,end}`; история ключевой ставки |
| `POST /api/calculate` | `{previous:ID,current:ID,target:npv|ec|nii,method:shapley|chain,orders:16|32|64|128}` |
| `POST /api/research` | `{snapshots:[ID], target, run?}` либо `{filename,content,target,run?}` |
| `POST /api/explain` | `{run:ID,question?}`; только сохранённый результат |
| `GET /api/job?id=…` | Прогресс и результат фоновой задачи |
| `POST /api/cancel` | `{job:ID}`; остановка между вычислительными шагами |
| `GET /api/history`, `/api/run?id=…` | Сохранённые расчёты и аудит |
| `POST /api/query` | `{sql:SELECT…}`; ограниченные витрины только для чтения |
| `GET /api/export?kind=…` | `project`, `run`, `trades`, `flows`, `report`, `curves`; `format=csv|xlsx` |

Расчётный результат сохраняется с копиями входов и хешем, зависящим от исходных данных, кривых, правил и версии. Изменение текущего портфеля не меняет уже сохранённое объяснение. Смена даты/метрики/параметров требует нового расчёта. Кэш готового результата можно открыть повторно.
