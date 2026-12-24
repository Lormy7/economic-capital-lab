const $ = (s) => document.querySelector(s);
const esc = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const num = (v, n = 2) =>
  Number(v).toLocaleString("ru-RU", {
    minimumFractionDigits: n,
    maximumFractionDigits: n,
  });
const rub = (v) => num(v, 2) + " ₽";
const mil = (v) => num(v / 1e6, 3);
const signed = (v) => (v > 0 ? "+" : "") + num(v / 1e6, 4);
const pct = (v) => num(v * 100, 2) + "%";
const dt = (v) => (v ? v.split("-").reverse().join(".") : "—");
const qs = (v) => encodeURIComponent(v);
const metricNames = { ec: "Экономический капитал", npv: "NPV", nii: "NII" };
const typeNames = {
  ANN: "Аннуитет",
  RGM: "Дифференцированные",
  SIMPLE: "Простой / явный график",
};
const state = {
  boot: null,
  page: "analysis",
  scope: localStorage.getItem("ec-scope") || "",
  previous: "",
  current: "",
  date: "",
  result: null,
  target: "ec",
  method: "shapley",
  orders: 16,
  job: null,
  snapshot: null,
  search: "",
  type: "all",
  pageNum: 1,
  preview: null,
  file: null,
  research: null,
  researchTarget: "npv",
  researchColumn: "",
  researchFile: null,
  researchProfile: null,
  timeline: null,
  curve: null,
  curveId: "",
  scenario: "up",
  curveHorizon: "30",
  question: "",
  explanation: null,
  history: null,
  reference: null,
  generatorDraft: {},
  dialogTrigger: null,
};

async function api(path, body) {
  const response = await fetch(
    path,
    body === undefined
      ? {}
      : {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": state.boot?.csrf || "",
          },
          body: JSON.stringify(body),
        },
  );
  const data = await response.json();
  if (!response.ok) throw Error(data.error || "Не удалось выполнить запрос");
  return data;
}
function notice(text, ok = false) {
  $("#notice").textContent = text;
  $("#notice").hidden = !text;
  $("#notice").classList.toggle("ok", ok);
}
function scopes() {
  const map = new Map();
  for (const s of state.boot.snapshots) map.set(s.lineage, s.name);
  return [...map.entries()];
}
function snapshots() {
  const map = new Map();
  for (const s of state.boot.snapshots.filter((s) => s.lineage === state.scope))
    map.set(s.date, s);
  return [...map.values()].sort((a, b) => a.date.localeCompare(b.date));
}
function findSnapshot(date) {
  return snapshots().find((s) => s.date === date);
}
function selections() {
  if (!scopes().some(([key]) => key === state.scope))
    state.scope = scopes().at(-1)?.[0] || "";
  const list = snapshots();
  if (!list.some((s) => s.date === state.current))
    state.current = list.at(-1)?.date || "";
  if (
    !list.some((s) => s.date === state.previous) ||
    state.previous >= state.current
  )
    state.previous = list.at(-2)?.date || list[0]?.date || "";
  if (!list.some((s) => s.date === state.date)) state.date = state.current;
  localStorage.setItem("ec-scope", state.scope);
}
async function refresh() {
  state.boot = await api("/api/bootstrap");
  selections();
}
const disabled = () => (state.job ? "disabled" : "");
function options(rows, value) {
  return rows
    .map(
      ([v, label]) =>
        `<option value="${esc(v)}" ${String(v) === String(value) ? "selected" : ""}>${esc(label)}</option>`,
    )
    .join("");
}
function select(id, label, rows, value, extra = "") {
  return `<label class="field"><span>${label}</span><select id="${id}" ${extra}>${options(rows, value)}</select></label>`;
}
function dateInput(id, label, value) {
  return `<label class="field"><span>${label}</span><input id="${id}" type="date" list="available-dates" value="${esc(value)}" ${disabled()}></label>`;
}
function scopeControl() {
  return select("scope", "Портфель", scopes(), state.scope, disabled());
}
function datesList() {
  const dates = [
    ...new Set([
      ...snapshots().map((s) => s.date),
      ...(state.page === "curves" ? state.boot.curves.map((c) => c.date) : []),
    ]),
  ].sort();
  return `<datalist id="available-dates">${dates.map((d) => `<option value="${d}">${dt(d)}</option>`).join("")}</datalist>`;
}
function heading(title, text, actions = "") {
  return `<div class="page-title"><div><h1>${title}</h1><p>${text}</p></div><div class="row">${actions}</div></div>`;
}
function table(head, rows, cls = "") {
  return `<div class="table-wrap"><table class="${cls}"><thead><tr>${head.map((h) => `<th${h[1] ? ' class="' + h[1] + '"' : ""}>${h[0]}</th>`).join("")}</tr></thead><tbody>${rows.join("") || `<tr><td colspan="${head.length}" class="muted">Нет данных</td></tr>`}</tbody></table></div>`;
}
function exports(kind, id, label = "Экспорт") {
  return `<a class="button" href="/api/export?kind=${kind}&id=${qs(id)}">${label} CSV</a><a class="button" href="/api/export?kind=${kind}&id=${qs(id)}&format=xlsx">XLSX</a>`;
}

function bars(rows, name = "Вклады факторов") {
  const list = rows.slice(0, 8),
    max = Math.max(1, ...list.map((r) => Math.abs(r.value)));
  return `<div class="bar-list" role="img" aria-label="${esc(name)}">${list.map((r) => `<div class="bar-row"><div><span>${esc(r.name)}</span><strong>${signed(r.value)}</strong></div><div class="bar-track"><span style="width:${Math.max(0.3, (Math.abs(r.value) / max) * 100)}%;background:${r.value < 0 ? "#99a5b8" : "#2458be"}"></span></div></div>`).join("")}</div>`;
}
function lineChart(series, formatter = (v) => num(v, 1), title = "График") {
  const W = 850,
    H = 260,
    L = 65,
    R = 22,
    T = 18,
    B = 42,
    all = series.flatMap((s) => s.points);
  if (!all.length) return "";
  const x0 = Math.min(...all.map((p) => p.x)),
    x1 = Math.max(...all.map((p) => p.x)),
    ymin = Math.min(...all.map((p) => p.y)),
    ymax = Math.max(...all.map((p) => p.y));
  const pad = Math.max((ymax - ymin) * 0.15, Math.abs(ymax) * 0.03, 1e-5),
    lo = ymin >= 0 ? Math.max(0, ymin - pad) : ymin - pad,
    hi = ymax + pad;
  const x = (v) => L + ((v - x0) / Math.max(x1 - x0, 1e-10)) * (W - L - R),
    y = (v) => T + ((hi - v) / (hi - lo)) * (H - T - B);
  let html = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(title)}">`;
  for (let i = 0; i < 5; i++) {
    const v = lo + ((hi - lo) * i) / 4;
    html += `<path d="M${L} ${y(v)}H${W - R}" stroke="#e8ebf0"/><text x="${L - 10}" y="${y(v) + 4}" text-anchor="end">${esc(formatter(v))}</text>`;
  }
  const rawTicks = series[0].points.filter(
    (_, i, a) =>
      i === 0 ||
      i === a.length - 1 ||
      i % Math.max(1, Math.ceil(a.length / 5)) === 0,
  );
  const numericLabels = series[0].points.every((p) =>
    /^[-+0-9.,\s]+$/.test(String(p.label ?? p.x)),
  );
  const ticks = numericLabels
    ? Array.from({ length: 6 }, (_, i) => ({
        x: x0 + ((x1 - x0) * i) / 5,
        label: num(
          x0 + ((x1 - x0) * i) / 5,
          x1 - x0 < 0.1 ? 3 : x1 - x0 < 2 ? 2 : 1,
        ),
      }))
    : rawTicks;
  for (const p of ticks)
    html += `<text x="${x(p.x)}" y="${H - 12}" text-anchor="middle">${esc(p.label ?? num(p.x, 1))}</text>`;
  for (const [i, s] of series.entries())
    html += `<path d="${s.points.map((p, j) => (j ? "L" : "M") + x(p.x) + "," + y(p.y)).join(" ")}" stroke="${i ? "#2458be" : "#252b34"}" stroke-width="2" fill="none" ${i ? 'stroke-dasharray="5 4"' : ""}/>${s.points.map((p) => `<circle cx="${x(p.x)}" cy="${y(p.y)}" r="2" fill="${i ? "#2458be" : "#252b34"}"><title>${esc(p.label ?? p.x)}: ${esc(formatter(p.y))}</title></circle>`).join("")}`;
  return html + "</svg>";
}
function calcSettings() {
  const s = state.boot.settings;
  return `<details><summary>Правила расчёта</summary><form id="settings-form"><div class="grid">
    ${select(
      "annuity",
      "Аннуитет",
      [
        ["monthly", "Номинальный месячный платёж"],
        ["actual", "Платёж по фактическим периодам"],
      ],
      s.annuity,
    )}
    ${select(
      "projection",
      "Будущая плавающая ставка",
      [
        ["last_known", "Последняя известная КС"],
        ["indicator_curve", "Загруженная кривая индикатора"],
      ],
      s.projection,
    )}
    ${select(
      "floating-discount",
      "Дисконтирование плавающих сделок",
      [
        ["base", "Базовая кривая во всех сценариях"],
        ["scenario", "Кривая выбранного сценария"],
      ],
      s.floating_discount,
    )}
    <label class="field"><span>Горизонт NII, месяцев</span><input id="nii-months" type="number" min="1" max="120" value="${s.nii_months}"></label>
    </div><p class="help">КС берётся только из данных, известных на дату среза. NII — начисленный чистый процентный доход на убывающем портфеле, без новых сделок. Изменение базы процентов сохраняет явно заданный платёж.</p><button type="submit" ${disabled()}>Сохранить правила</button></form></details>`;
}
function analysis() {
  const r = state.result,
    available = snapshots(),
    old = findSnapshot(state.previous),
    current = findSnapshot(state.current);
  let html = heading(
    "Факторный анализ",
    "Выберите две даты одного портфеля. Расчёт покажет изменение метрики и вклад каждого фактора.",
    r ? exports("report", r.id, "Отчёт") : "",
  );
  html += `<div class="controls"><div class="row">${scopeControl()}${dateInput("previous", "Было", state.previous)}${dateInput("current", "Стало", state.current)}${select("target", "Метрика", Object.entries(metricNames), state.target, disabled())}${select(
    "method",
    "Метод",
    [
      ["shapley", "Шепли"],
      ["chain", "Цепные подстановки"],
    ],
    state.method,
    disabled(),
  )}${
    state.method === "shapley"
      ? select(
          "orders",
          "Порядков",
          [
            [16, "16 · быстрее"],
            [32, "32"],
            [64, "64"],
            [128, "128 · точнее"],
          ],
          state.orders,
          disabled(),
        )
      : ""
  }<button class="primary" data-action="calculate" ${disabled()}>Рассчитать</button></div>${datesList()}<p class="help">Доступны даты: ${available.map((s) => dt(s.date)).join(", ")}.</p></div>`;
  if (!old || !current || state.previous >= state.current)
    html +=
      '<p class="note">Для факторного анализа нужны два среза на разные даты. Загрузите следующий срез в этот же портфель или создайте синтетические данные.</p>';
  if (!r)
    html += `<div class="empty">${state.job ? "Расчёт выполняется. Можно просматривать другие разделы." : "Результат появится после расчёта."}</div>`;
  else {
    html += `<dl class="summary"><div><dt>${esc(r.target_name)} · ${dt(r.previous_date)}</dt><dd>${mil(r.before)} <small>млн ₽</small></dd></div><div><dt>${esc(r.target_name)} · ${dt(r.current_date)}</dt><dd>${mil(r.after)} <small>млн ₽</small></dd></div><div><dt>Изменение между датами</dt><dd>${signed(r.delta)} <small>млн ₽</small></dd></div><div><dt>Остаток разложения</dt><dd>${num(r.residual, 5)} <small>₽</small></dd></div></dl>`;
    html += `<div class="two"><section><h2>Что изменило показатель</h2><p class="help">Крупнейшие вклады, млн ₽. Положительный вклад увеличивает выбранную метрику.</p><div class="chart-wrap">${bars([...r.factors].sort((a, b) => Math.abs(b.value) - Math.abs(a.value)))}</div><p class="help">${r.approximate ? "Оценка Шепли по " + r.orders + " порядкам" : r.method === "chain" ? "Фиксированный порядок подстановок" : "Точный Шепли"} · ${r.evaluations} состояний · ${num(r.elapsed_seconds, 1)} с.</p></section><section><h2>Стоимость и процентный риск</h2>${table(
      [["Сценарий"], ["NPV, млн ₽", "num"], ["dNPV, млн ₽", "num"]],
      r.current.scenarios.map(
        (s) =>
          `<tr><td>${esc(s.name || s.id)}${s.id === r.current.worst ? " · худший" : ""}</td><td class="num">${mil(s.npv)}</td><td class="num">${signed(s.dnpv)}</td></tr>`,
      ),
    )}<p class="help">dNPV = NPV стресса − NPV базы. EC — положительная величина наибольшей потери. NPV и EC не являются прибылью за месяц.</p></section></div>`;
    html += `<details><summary>Все факторы · ${r.factors.length}</summary>${table(
      [
        ["Фактор"],
        ["Изменение в данных"],
        ["Вклад, млн ₽", "num"],
        ["Вариативность по порядкам, млн ₽", "num"],
      ],
      r.factors.map(
        (f) =>
          `<tr><td class="name">${esc(f.name)}</td><td class="wrap">${f.example ? esc(String(f.example.before ?? "нет") + " → " + String(f.example.after ?? "нет")) + '<br><span class="muted">' + esc(f.example.id) + "; договоров: " + f.changed + "</span>" : f.kind === "curve" ? pct(f.before) + " → " + pct(f.after) : f.changed + " изменений"}</td><td class="num">${signed(f.value)}</td><td class="num">${f.order_variability ? mil(f.order_variability) : "—"}</td></tr>`,
      ),
    )}<p class="help">Вариативность показывает зависимость приближённых вкладов от парных порядков. Совпадение суммы вкладов не доказывает точность каждого вклада.</p></details>`;
    html += `<details><summary>Взаимодействия факторов</summary><p class="help">Сравниваем совместное изменение двух факторов с суммой их отдельных изменений относительно начального среза. Это отдельная проверка, а не дополнительное слагаемое поверх вкладов Шепли.</p>${table(
      [["Фактор A"], ["Фактор B"], ["Совместный эффект, млн ₽", "num"]],
      r.interactions.map(
        (x) =>
          `<tr><td>${esc(x.a)}</td><td>${esc(x.b)}</td><td class="num">${signed(x.value)}</td></tr>`,
      ),
    )}</details>`;
    html += `<details><summary>Сравнение с цепными подстановками</summary>${table(
      [
        ["Фактор"],
        ["Шепли / выбранный метод, млн ₽", "num"],
        ["Цепные подстановки, млн ₽", "num"],
      ],
      r.chain_baseline.map(
        (x, i) =>
          `<tr><td>${esc(x.name)}</td><td class="num">${signed(r.factors[i].value)}</td><td class="num">${signed(x.value)}</td></tr>`,
      ),
    )}</details>`;
    html += `<section class="section"><h2>Объяснение результата</h2><p class="help">Локальная языковая модель объясняет готовые результаты. Проверенные числа выводятся из расчётных фактов.</p><div id="explanation">${explanationHtml()}</div><form id="question-form" class="question"><label class="field"><span>Вопрос по этому расчёту</span><input id="question" value="${esc(state.question)}" placeholder="Какой фактор сильнее повлиял на результат?" maxlength="1000"></label><button type="submit" ${disabled()}>Объяснить с LLM</button></form></section>`;
    html += `<details><summary>Источники и ограничения результата</summary><div class="source-list">${Object.entries(
      r.sources || {},
    )
      .map(
        ([k, v]) =>
          `<p>${esc({ previous: "Портфель: было", current: "Портфель: стало", previous_curve: "Кривая: было", current_curve: "Кривая: стало" }[k] || k)}: ${esc(v)}</p>`,
      )
      .join(
        "",
      )}${r.limitations.map((x) => `<p>${esc(x)}</p>`).join("")}</div><a href="/api/export?kind=run&id=${qs(r.id)}">Скачать расчёт с исходными данными JSON</a></details>`;
  }
  html += `<details><summary>График по датам портфеля</summary><div class="row"><p class="help">${metricNames[state.target]} для каждого доступного среза.</p><button data-action="timeline" ${disabled()}>Построить график</button></div>${state.timeline ? `<div class="chart-wrap">${lineChart([{ points: state.timeline.rows.map((r, i) => ({ x: i, y: r.value / 1e6, label: dt(r.date) })) }], (v) => num(v, 2), "Метрика по датам")}</div><p class="help">${metricNames[state.timeline.target]}, млн ₽.</p>` : ""}</details>`;
  html += researchHtml() + calcSettings();
  return html;
}
function explanationHtml() {
  const e = state.explanation;
  if (!e)
    return '<p class="muted small">Нажмите «Объяснить с LLM» или задайте вопрос.</p>';
  return `<p>${esc(e.summary)}</p><ul class="facts">${e.facts.map((f) => `<li><strong>[${esc(f.id)}]</strong> ${esc(f.text)}</li>`).join("")}</ul><p class="help">${esc(e.limitation)}<br>${esc(e.provider)}. ${esc(e.verification)}</p>`;
}
function researchHtml() {
  const r = state.research;
  let html = `<details id="research"><summary>Зависимости, важность и качество модели</summary><p class="help">Отдельное исследование данных: числовые и категориальные признаки определяются автоматически. Здесь объясняется прогноз модели, а не точное значение EC.</p><div class="row">${select(
    "research-target",
    "Метрика сделок",
    [
      ["npv", "NPV"],
      ["nii", "NII"],
    ],
    state.researchTarget,
  )}<button data-action="research-current" ${disabled()}>Исследовать портфель</button></div><details><summary>Исследовать другую таблицу</summary><p class="help">CSV/Excel с признаками и числовой целевой метрикой. Минимум 30 строк; качество проверяется на отложенных данных.</p><div class="row"><label class="field grow"><span>Таблица</span><input type="file" id="research-file" accept=".csv,.xlsx,.json"></label>${
    state.researchProfile
      ? select(
          "research-column",
          "Целевая метрика",
          state.researchProfile.fields
            .filter((f) => f.kind === "number")
            .map((f) => [f.key, f.name]),
          state.researchColumn ||
            state.researchProfile.fields.find((f) => f.kind === "number")?.key,
        )
      : ""
  }<button data-action="research-file" ${disabled()}>Исследовать таблицу</button></div></details>`;
  if (r && !r.available) html += `<p class="note space">${esc(r.reason)}</p>`;
  if (r?.available) {
    html += `<p class="note space">${esc(r.quality)}. ${esc(r.split)}. ${r.train_rows} обучающих строк, ${r.test_rows} проверочных.</p><dl class="summary"><div><dt>Ошибка модели MAE</dt><dd>${num(r.mae, 2)}</dd></div><div><dt>Ошибка линейной модели</dt><dd>${num(r.linear_mae, 2)}</dd></div><div><dt>Ошибка постоянного прогноза</dt><dd>${num(r.constant_mae, 2)}</dd></div></dl><h3>Глобальная важность</h3>${table(
      [["Признак"], ["Средний модуль SHAP", "num"], ["Доля важности", "num"]],
      r.global
        .slice(0, 15)
        .map(
          (f) =>
            `<tr><td>${esc(f.name)}</td><td class="num">${num(f.importance, 2)}</td><td class="num">${pct(f.share)}</td></tr>`,
        ),
    )}<h3>Взаимодействия в модели</h3>${table(
      [["Признак A"], ["Признак B"], ["Доля среди взаимодействий, %", "num"]],
      r.interactions.map(
        (p) =>
          `<tr><td>${esc(p.a)}</td><td>${esc(p.b)}</td><td class="num">${num(p.strength, 2)}</td></tr>`,
      ),
    )}`;
    for (const response of r.responses) {
      html += `<h3>${esc(response.name)}</h3><div class="chart-wrap">${lineChart([{ points: response.points.map((p, i) => ({ x: response.kind === "category" ? i : Number(p.x), y: p.y, label: String(p.x).slice(0, 14) })) }], (v) => num(v, 1), "Зависимость прогноза от признака")}</div>`;
    }
    html += `<h3>Локальные объяснения прогноза</h3>${table(
      [
        ["Наблюдение"],
        ["Факт", "num"],
        ["Прогноз", "num"],
        ["Ошибка модели", "num"],
        ["Подробности"],
      ],
      r.local.map(
        (x, i) =>
          `<tr><td>${esc(x.id)}</td><td class="num">${num(x.actual, 2)}</td><td class="num">${num(x.prediction, 2)}</td><td class="num">${num(x.error, 2)}</td><td><button class="link" data-local="${i}">Вклады</button></td></tr>`,
      ),
    )}<p class="help">Устойчивость важности на двух подвыборках: ${r.stability.map((v) => num(v, 2)).join("; ")}. Это результаты проведённых проверок, а не гарантия качества.</p><ul class="help">${r.limitations.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>`;
  }
  if (r?.profile)
    html += `<details><summary>Проверка входных признаков</summary>${table(
      [
        ["Поле"],
        ["Тип"],
        ["Пропуски", "num"],
        ["Различных значений", "num"],
        ["Диапазон"],
        ["Выбросы", "num"],
        ["Примечание"],
      ],
      r.profile.fields.map(
        (f) =>
          `<tr><td>${esc(f.name)}</td><td>${f.kind === "number" ? "Число" : "Категория"}</td><td class="num">${f.missing}</td><td class="num">${f.unique}</td><td>${f.kind === "number" ? num(f.min, 2) + " … " + num(f.max, 2) : "—"}</td><td class="num">${f.outliers ?? "—"}</td><td>${esc(f.reason || "")}</td></tr>`,
      ),
    )}</details>`;
  return html + "</details>";
}

function genField(key, label, extra = "") {
  const p = { ...state.boot.generator, ...state.generatorDraft };
  return `<label class="field"><span>${label}</span><input name="${key}" type="${key === "date" ? "date" : "number"}" value="${esc(p[key])}" ${extra} required></label>`;
}
function generatorForm() {
  const p = { ...state.boot.generator, ...state.generatorDraft };
  return `<details id="generator"><summary>Создать синтетический портфель</summary><form id="generator-form"><div class="grid">${genField("count", "Сделок в первом срезе", 'min="1" max="5000" step="1"')}${genField("periods", "Количество месячных срезов", 'min="2" max="24" step="1"')}${genField("date", "Первая дата")}${genField("seed", "Seed", 'min="0" step="1"')}</div><details><summary>Распределения и условия сделок</summary><div class="grid">${genField("min_amount", "Минимальная сумма, ₽", 'min="1" step="any"')}${genField("max_amount", "Максимальная сумма, ₽", 'min="1" step="any"')}${genField("min_months", "Минимальный срок, месяцев", 'min="1" max="720"')}${genField("max_months", "Максимальный срок, месяцев", 'min="1" max="720"')}${genField("annuity", "Аннуитет, %", 'min="0" max="100" step="any"')}${genField("equal", "Дифференцированные, %", 'min="0" max="100" step="any"')}${genField("floating", "Плавающая ставка, %", 'min="0" max="100" step="any"')}${genField("liabilities", "Обязательства, %", 'min="0" max="100" step="any"')}${genField("short", "Срок до 2 лет, %", 'min="0" max="100" step="any"')}${genField("medium", "Срок от 2 до 5 лет, %", 'min="0" max="100" step="any"')}${genField("cpr", "CPR активов, % годовых", 'min="0" max="90" step="any"')}${genField("subsidized", "Субсидируемые активы, %", 'min="0" max="100" step="any"')}${genField("subsidy", "Субсидия, % годовых", 'min="0" max="50" step="any"')}${genField("growth", "Новые / закрытые сделки за месяц, %", 'min="-50" max="100" step="any"')}${genField("coupon_shift", "Изменение купона за месяц, б.п.", 'min="-1000" max="1000" step="any"')}${genField("curve_shift", "Сдвиг кривой за месяц, б.п.", 'min="-1000" max="1000" step="any"')}<label class="field"><span>База первого среза</span><select name="day_count">${options(
    [
      ["ACT/360", "ACT/360"],
      ["ACT/365", "ACT/365"],
      ["ACT/ACT ISDA", "ACT/ACT ISDA"],
    ],
    p.day_count,
  )}</select></label><label class="field"><span>База следующих срезов</span><select name="next_day_count">${options(
    [
      ["ACT/360", "ACT/360"],
      ["ACT/365", "ACT/365"],
      ["ACT/ACT ISDA", "ACT/ACT ISDA"],
    ],
    p.next_day_count,
  )}</select></label></div><p class="help">Оставшаяся доля типов платежей — SIMPLE; сроков — свыше 5 лет. Доли задают вероятности. При одинаковых параметрах и seed данные воспроизводятся.</p></details><div class="row space"><button class="primary" type="submit" ${disabled()}>Создать портфель</button><span class="help">Создаются связанные срезы с учётом прошедших платежей.</span></div></form></details>`;
}
function importPreview() {
  const p = state.preview;
  if (!p) return "";
  return `<div class="space"><h3>Проверка файла</h3><p>${esc(p.filename)}: ${p.count} корректных сделок, ошибок: ${p.errors.length}. Даты: ${p.dates.map(dt).join(", ")}.</p>${p.skipped_description_rows.length ? '<p class="help">Строка с пояснениями столбцов распознана и пропущена.</p>' : ""}${p.warnings.map((x) => `<p class="note">${esc(x)}</p>`).join("")}${
    p.errors.length
      ? `<ul class="errors">${p.errors
          .slice(0, 12)
          .map(
            (e) =>
              `<li>Строка ${e.row}, сделка ${esc(e.deal_id)}: ${esc(e.message)}</li>`,
          )
          .join(
            "",
          )}</ul><label class="check"><input type="checkbox" id="accept-valid"><span>Загрузить только ${p.count} корректных строк. ${p.errors.length} ошибочных строк останутся в отчёте загрузки.</span></label>`
      : ""
  }<div class="row space"><label class="field grow"><span>Название портфеля</span><input id="import-name" value="Загруженный портфель"></label><button class="primary" data-action="commit-import" ${disabled()}>${p.errors.length ? "Загрузить корректные строки" : "Загрузить данные"}</button></div></div>`;
}
function portfolio() {
  const s = state.snapshot,
    meta = findSnapshot(state.date);
  let html = heading(
    "Портфель сделок",
    "Загрузите данные преподавателя или создайте воспроизводимый пример. Каждый срез хранится отдельно.",
  );
  html += `<details id="upload"><summary>Загрузить сделки CSV или Excel</summary><p class="help">Поддерживаются исходные поля преподавателя: report_dttm, deal_id, discriminator и другие. Даты и ошибки проверяются до сохранения. Второй месяц загружайте в тот же портфель.</p><div class="row"><label class="field grow"><span>Файл со сделками</span><input type="file" id="trades-file" accept=".csv,.xlsx,.json"></label><label class="field"><span>Лист Excel, если нужен другой</span><input id="import-sheet" placeholder="Тестовые сделки"></label><button data-action="preview-import" ${disabled()}>Проверить файл</button></div><p class="help"><a href="/api/sample?name=input.csv">Пример преподавателя</a> · <a href="/api/sample?name=expected.csv">Контрольный выход калькулятора</a></p>${importPreview()}<details><summary>Восстановить полный проект JSON</summary><input type="file" id="project-file" accept=".json"><p class="help">Восстанавливаются срезы, кривые и история ключевой ставки из ранее выгруженного проекта.</p></details></details>`;
  html += generatorForm();
  html += `<section class="section"><div class="row spread"><div class="row">${scopeControl()}${dateInput("data-date", "Дата среза", state.date)}</div><div class="row">${meta ? exports("trades", meta.id) : ""}<button data-action="single-value" ${disabled()}>Рассчитать срез</button></div></div>${datesList()}`;
  if (!meta)
    return (
      html +
      '<p class="empty">На эту дату нет данных. Выберите одну из доступных дат.</p></section>'
    );
  if (!s || s.id !== meta.id)
    return html + '<p class="empty">Загружаем сделки…</p></section>';
  html += `<p class="source"><strong>${esc(s.source)}</strong> · ${s.trades.length} сделок · ${dt(s.date)}</p>`;
  if (s.rejected_rows?.length)
    html += `<p class="note">При загрузке исключено ошибочных строк: ${s.rejected_rows.length}. <button class="link" data-action="import-errors">Посмотреть ошибки</button></p>`;
  if (s.import_warnings?.length)
    html += s.import_warnings
      .map((x) => `<p class="note">${esc(x)}</p>`)
      .join("");
  if (!s.curve_id && !s.curve)
    html +=
      '<p class="note">Для этого среза ещё не выбрана кривая. <a href="#curves">Загрузить или назначить кривую</a>.</p>';
  const rows = s.trades.filter(
    (t) =>
      (!state.search ||
        t.deal_id.toLowerCase().includes(state.search.toLowerCase())) &&
      (state.type === "all" || t.discriminator === state.type),
  );
  const pages = Math.max(1, Math.ceil(rows.length / 15));
  state.pageNum = Math.min(state.pageNum, pages);
  html += `<div class="row space"><label class="field grow"><span>Поиск по номеру</span><input id="search" value="${esc(state.search)}" placeholder="Номер сделки"></label>${select("type-filter", "Тип платежей", [["all", "Все типы"], ...Object.entries(typeNames)], state.type)}</div><div class="space">${table(
    [
      ["Сделка"],
      ["Позиция"],
      ["Остаток, ₽", "num"],
      ["Платежи"],
      ["Ставка"],
      ["Купон / маржа", "num"],
      ["База"],
      ["Погашение"],
      [""],
    ],
    rows
      .slice((state.pageNum - 1) * 15, state.pageNum * 15)
      .map(
        (t) =>
          `<tr><td><button class="link" data-deal="${esc(t.deal_id)}">${esc(t.deal_id)}</button></td><td>${t.current_principal_amt < 0 ? "Обязательство" : "Актив"}</td><td class="num">${num(Math.abs(t.current_principal_amt), 2)}</td><td>${typeNames[t.discriminator]}</td><td>${t.rate_type_cd === "FLOAT" ? "Плавающая" : "Фиксированная"}</td><td class="num">${pct(t.interest_rate)}</td><td>${esc(t.day_convention_cd)}</td><td>${dt(t.maturity_dttm)}</td><td><button class="link" data-edit="${esc(t.deal_id)}">Изменить</button></td></tr>`,
      ),
  )}</div><div class="table-foot"><span>Найдено ${rows.length} из ${s.trades.length}; на странице ${Math.min(rows.length, (state.pageNum - 1) * 15 + 1)}–${Math.min(rows.length, state.pageNum * 15)} · объём выбранных сделок ${rub(rows.reduce((a, t) => a + Math.abs(t.current_principal_amt), 0))}</span><div class="row center"><button data-action="prev-page" ${state.pageNum <= 1 ? "disabled" : ""}>Назад</button><span>${state.pageNum}/${pages}</span><button data-action="next-page" ${state.pageNum >= pages ? "disabled" : ""}>Далее</button></div></div></section>`;
  return html;
}

function curvePage() {
  const snapshot = findSnapshot(state.date),
    c = state.curve;
  let html = heading(
    "Кривые и ставки",
    "Выберите срез, источник кривой и сценарий. Ставки и дисконт-факторы хранятся на конкретные даты.",
  );
  html += `<div class="controls"><div class="row">${scopeControl()}${dateInput("curve-date", "Дата", state.date)}${select(
    "curve-select",
    "Кривая",
    state.boot.curves
      .filter((c) => c.date === state.date)
      .map((c) => [c.id, c.source]),
    state.curveId,
  )}<button data-action="bind-curve" ${disabled()}>Использовать для среза</button></div>${datesList()}</div>`;
  if (c) {
    const scenario =
      c.scenarios.find((s) => s.id === state.scenario) ||
      c.scenarios.find((s) => s.id !== "base") ||
      c.scenarios[0];
    state.scenario = scenario.id;
    const base = c.scenarios[0],
      tenors = [
        ...new Set([...base.nodes, ...scenario.nodes].map((n) => n.tenor)),
      ]
        .sort((a, b) => a - b)
        .filter(
          (t) =>
            state.curveHorizon === "all" || t <= Number(state.curveHorizon),
        );
    const rate = (nodes, t) => {
      if (t <= nodes[0].tenor) return nodes[0].rate;
      for (let i = 1; i < nodes.length; i++) {
        if (t <= nodes[i].tenor) {
          const a = nodes[i - 1],
            b = nodes[i];
          return (
            a.rate + ((b.rate - a.rate) * (t - a.tenor)) / (b.tenor - a.tenor)
          );
        }
      }
      return nodes.at(-1).rate;
    };
    html += `<div class="row spread"><p class="source"><strong>${esc(c.source)}</strong> · ${dt(c.date)}${c.source_date && c.source_date !== c.date ? " · источник за " + dt(c.source_date) : ""}</p><div class="row">${select(
      "curve-horizon",
      "Горизонт графика",
      [
        [5, "5 лет"],
        [10, "10 лет"],
        [30, "30 лет"],
        ["all", "Весь диапазон"],
      ],
      state.curveHorizon,
    )}${select(
      "curve-scenario",
      "Сценарий",
      c.scenarios
        .filter((s) => s.id !== "base")
        .map((s) => [s.id, s.name || s.id]),
      state.scenario,
    )}</div></div><div class="chart-wrap">${lineChart([{ points: tenors.map((t) => ({ x: t, y: rate(base.nodes, t) * 100, label: num(t, 1) })) }, { points: tenors.map((t) => ({ x: t, y: rate(scenario.nodes, t) * 100, label: num(t, 1) })) }], (v) => num(v, 1) + "%", "Базовая и стрессовая кривые")}</div><div class="legend"><span><i></i>Базовая</span><span><i class="blue"></i>${esc(scenario.name || scenario.id)}</span><span>Горизонт, лет</span></div><div class="row space">${exports("curves", state.curveId, "Кривые")}</div>`;
    if (c.convention) html += `<p class="note space">${esc(c.convention)}</p>`;
    html += `<details><summary>Изменить узлы базовой кривой</summary><p class="help">Создаётся новая пользовательская кривая и набор стандартных стрессов. Импортированные сценарии и DF не перезаписываются.</p><form id="nodes-form">${table(
      [["Срок, лет"], ["Ставка, %"]],
      c.nodes.map(
        (n, i) =>
          `<tr><td>${num(n.tenor, 4)}</td><td><label class="screen-reader" for="node-${i}">Ставка ${num(n.tenor, 4)} лет</label><input id="node-${i}" name="node-${i}" type="number" step="any" value="${num(
            n.rate * 100,
            6,
          )
            .replace(/\s/g, "")
            .replace(",", ".")}" required></td></tr>`,
      ),
    )}<button class="space" type="submit" ${disabled()}>Сохранить узлы</button></form></details>`;
  } else
    html +=
      '<p class="empty">За эту дату нет кривой. Загрузите файл или запросите данные MOEX.</p>';
  html += `<details><summary>Загрузить кривые из CSV или Excel</summary><p class="help">CSV: date;tenor;rate либо date;tenor;df. Ставки — доли, сроки — годы. Для нескольких сценариев добавьте scenario. Поддерживается лист «1 сделка» преподавательского Excel.</p><div class="row"><label class="field grow"><span>Файл кривых</span><input type="file" id="curve-file" accept=".csv,.xlsx"></label><button data-action="import-curves" ${disabled()}>Загрузить кривые</button></div><button class="space" data-action="bind-indicator" ${disabled()}>Использовать выбранную кривую как прогноз индикатора</button></details>`;
  html += `<details><summary>Обновить рыночные кривые</summary><p class="help">Прямой источник — MOEX ISS. Отдельно можно загрузить опубликованную ЦБ кривую ОФЗ с историей за полгода. Источник сохраняется явно. В выходные используется последняя доступная дата.</p><div class="row"><button data-action="moex-date" ${disabled()}>MOEX за ${dt(state.date)}</button><button data-action="moex-history" ${disabled()}>MOEX за даты портфеля</button><button data-action="market-history" ${disabled()}>История за полгода с сайта ЦБ</button></div></details>`;
  const p = state.boot.stress;
  html += `<details><summary>Параметры стандартных стрессов</summary><form id="stress-form"><div class="grid">${[
    ["parallel", "Параллельный сдвиг, б.п."],
    ["short", "Короткий сдвиг, б.п."],
    ["long", "Длинный сдвиг, б.п."],
    ["decay", "Затухание, лет"],
    ["floor", "Нижняя граница ставки, доля"],
    ["steep_short", "Наклон: короткий коэффициент"],
    ["steep_long", "Наклон: длинный коэффициент"],
    ["flat_short", "Уплощение: короткий коэффициент"],
    ["flat_long", "Уплощение: длинный коэффициент"],
  ]
    .map(
      ([k, label]) =>
        `<label class="field"><span>${label}</span><input name="${k}" type="number" step="any" value="${p[k]}" required></label>`,
    )
    .join(
      "",
    )}</div><p class="help">Учебная калибровка по материалам IRRBB2016/8-МР2020. Параметры изменяемые. Сценарии, импортированные из файла, используют свои значения.</p><button type="submit" ${disabled()}>Сохранить параметры</button></form></details>`;
  html += `<details><summary>История ключевой ставки</summary><p class="help">Значений:${state.boot.fixings.count}. Источник:${esc(state.boot.fixings.last?.source || "нет данных")}. Для среза используются только значения с датой не позже него.</p><div class="row"><label class="field grow"><span>CSV с полями date;rate</span><input type="file" id="fixings-file" accept=".csv,.xlsx"></label><button data-action="import-fixings" ${disabled()}>Загрузить историю</button><button data-action="cbr" ${disabled()}>Обновить с сайта ЦБ</button></div><p class="help"><a href="/api/sample?name=key-rate.csv">Скачать учебную историю из файла преподавателя</a></p></details>`;
  return html;
}

function historyPage() {
  const h = state.history;
  let html = heading(
    "История расчётов",
    "Сохранённые результаты, исходные данные и журнал изменений находятся в локальной базе.",
  );
  if (!h) return html + '<p class="empty">Загружаем историю…</p>';
  html += table(
    [
      ["Дата запуска"],
      ["Период"],
      ["Метрика"],
      ["Изменение, млн ₽", "num"],
      [""],
    ],
    h.runs.map(
      (r) =>
        `<tr><td>${new Date(r.created).toLocaleString("ru-RU")}</td><td>${dt(r.previous_date)} — ${dt(r.current_date)}</td><td>${metricNames[r.target] || r.target}</td><td class="num">${signed(r.delta)}</td><td><button class="link" data-run="${r.id}">Открыть</button></td></tr>`,
    ),
  );
  html += `<details><summary>Контрольные примеры преподавателя</summary><p class="help">Независимо рассчитываем входной CSV и сравниваем потоки с выходным. Технические строки не считаются платежами; готовый выход не используется как таблица ответов.</p><button data-action="reference" ${disabled()}>Запустить сверку</button>${state.reference ? referenceHtml(state.reference) : ""}</details>`;
  html += `<details><summary>Журнал изменений</summary>${table(
    [["Время"], ["Пользователь"], ["Действие"], ["Детали"]],
    h.audit.map(
      (r) =>
        `<tr><td>${new Date(r.created).toLocaleString("ru-RU")}</td><td>${esc(r.actor)}</td><td>${esc(r.action)}</td><td class="wrap">${esc(r.detail)}</td></tr>`,
    ),
  )}</details>`;
  html += `<details><summary>Запрос к витрине данных</summary><form id="query-form"><label class="field"><span>Только чтение: portfolio и curve_nodes</span><textarea id="sql" class="mono">SELECT date, COUNT(*) AS deals, SUM(ABS(principal)) AS volume FROM portfolio GROUP BY date ORDER BY date</textarea></label><button class="space" type="submit">Выполнить SELECT</button></form><div id="query-result" class="space"></div></details>`;
  html += `<details><summary>Провайдер объяснений LLM</summary><p class="help">По умолчанию используется установленная локальная модель. Внешний API получает агрегированные результаты только после вашего запроса объяснения.</p><form id="llm-form"><div class="grid">${select(
    "llm-provider",
    "Провайдер",
    [
      ["local", "Локальная модель"],
      ["api", "Совместимый API"],
    ],
    state.boot.llm.provider,
  )}<label class="field"><span>API endpoint</span><input id="llm-endpoint" placeholder="https://…/chat/completions" value="${esc(state.boot.llm.endpoint || "")}"></label><label class="field"><span>Модель API</span><input id="llm-model" value="${esc(state.boot.llm.provider === "api" ? state.boot.llm.model : "")}"></label><label class="field"><span>Ключ API, если требуется</span><input id="llm-key" type="password" autocomplete="off" placeholder="${state.boot.llm.has_api_key ? "Сохранён; пустое поле сохраняет ключ" : "Не задан"}"></label></div><p class="help">Локальная модель:${state.boot.llm.local_model_available ? "установлена" : "не установлена"}.</p><button type="submit">Сохранить провайдер</button></form></details>`;
  return html;
}
function referenceHtml(r) {
  return `<div class="space"><p>Рассчитано ${r.calculated} из ${r.input_rows}; совпало в пределах ${rub(r.tolerance)}: ${r.passed}. Ошибочных входных строк: ${r.rejected.length}.</p><p class="help">${esc(r.scope)}</p>${r.limitations.map((x) => `<p class="note">${esc(x)}</p>`).join("")}${table(
    [
      ["Сделка"],
      ["Тип"],
      ["Максимальное расхождение, ₽", "num"],
      ["Результат"],
    ],
    r.rows.map(
      (x) =>
        `<tr><td>${esc(x.id)}</td><td>${esc(x.type)} / ${esc(x.rate_type)}</td><td class="num">${num(x.max_difference, 2)}</td><td>${x.passed ? "Совпало" : "Есть расхождения"}</td></tr>`,
    ),
  )}</div>`;
}

function render() {
  if (!state.boot) return;
  const opened = new Set(
    [...document.querySelectorAll("#main details[open]")].map(
      (d) => d.id || d.querySelector("summary")?.textContent,
    ),
  );
  for (const a of document.querySelectorAll("nav a")) {
    if (a.hash === "#" + state.page) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  $("#main").innerHTML = (
    { analysis, portfolio, curves: curvePage, history: historyPage }[
      state.page
    ] || analysis
  )();
  for (const d of document.querySelectorAll("#main details"))
    if (opened.has(d.id || d.querySelector("summary")?.textContent))
      d.open = true;
  if (state.job)
    for (const e of document.querySelectorAll(
      "#main form input,#main form select,#main form textarea,#main form button",
    ))
      e.disabled = true;
}
async function loadView() {
  if (state.page === "portfolio") {
    const meta = findSnapshot(state.date);
    state.snapshot = meta ? await api("/api/snapshot?id=" + qs(meta.id)) : null;
    render();
  } else if (state.page === "curves") {
    const meta = findSnapshot(state.date);
    let selected = state.curveId;
    if (meta) {
      const s = await api("/api/snapshot?id=" + qs(meta.id));
      if (
        !state.boot.curves.some(
          (c) => c.id === selected && c.date === state.date,
        )
      )
        selected = s.curve_id;
    }
    const available = state.boot.curves.filter((c) => c.date === state.date);
    state.curveId = available.some((c) => c.id === selected)
      ? selected
      : available.at(-1)?.id || "";
    state.curve = state.curveId
      ? await api("/api/curve?id=" + qs(state.curveId))
      : null;
    render();
  } else if (state.page === "history") {
    state.history = await api("/api/history");
    render();
  }
}
async function navigate() {
  state.page = location.hash.slice(1) || "analysis";
  if (!["analysis", "portfolio", "curves", "history"].includes(state.page))
    state.page = "analysis";
  render();
  await loadView();
}
async function runJob(response, onDone) {
  if (response.cached) {
    notice("Открыт сохранённый результат.", true);
    await onDone(response.result);
    render();
    return;
  }
  notice("");
  state.job = response.job;
  $("#job").hidden = false;
  render();
  try {
    while (state.job === response.job) {
      const r = await api("/api/job?id=" + response.job);
      $("#job-progress").value = r.progress || 0;
      $("#job-label").textContent = "Выполняется";
      $("#job-message").textContent = r.message;
      if (r.status === "error") throw Error(r.error);
      if (r.status === "cancelled") {
        notice("Операция отменена. Данные портфеля доступны.", true);
        break;
      }
      if (r.status === "done") {
        await onDone(r.result);
        break;
      }
      await new Promise((resolve) => setTimeout(resolve, 700));
    }
  } finally {
    state.job = null;
    $("#job").hidden = true;
    render();
  }
}
async function fileData(input) {
  const file = input?.files?.[0];
  if (!file) throw Error("Сначала выберите файл");
  if (file.size > 25 * 1024 * 1024)
    throw Error("Файл должен быть не больше25 МБ");
  const bytes = new Uint8Array(await file.arrayBuffer());
  let text = "";
  for (let i = 0; i < bytes.length; i += 32768)
    text += String.fromCharCode(...bytes.subarray(i, i + 32768));
  return { filename: file.name, content: btoa(text) };
}
function modal(html) {
  state.dialogTrigger = document.activeElement;
  $("#dialog-content").innerHTML = html;
  $("#dialog").showModal();
}
function closeModal() {
  $("#dialog").close();
  state.dialogTrigger?.focus();
}
async function openDeal(id) {
  const meta = findSnapshot(state.date);
  if (!meta) throw Error("Выберите срез");
  modal(
    `<div class="dialog-head"><h2>Сделка ${esc(id)}</h2><button class="close quiet" data-action="close-modal" aria-label="Закрыть">×</button></div><p class="muted">Рассчитываем денежные потоки…</p>`,
  );
  try {
    const out = await api("/api/deal?id=" + qs(meta.id) + "&deal=" + qs(id)),
      d = out.valuation.deals[0],
      t = out.trade;
    $("#dialog-content").innerHTML =
      `<div class="dialog-head"><div><h2>Сделка ${esc(id)}</h2><p class="help">${typeNames[t.discriminator]} · ${dt(state.date)} · ${esc(t.day_convention_cd)}</p></div><button class="close quiet" data-action="close-modal" aria-label="Закрыть">×</button></div><dl class="summary"><div><dt>Остаток</dt><dd>${mil(t.current_principal_amt)} <small>млн ₽</small></dd></div><div><dt>NPV</dt><dd>${mil(d.npv)} <small>млн ₽</small></dd></div><div><dt>Номинальная ставка / маржа</dt><dd>${pct(t.interest_rate)}</dd></div></dl>${d.warnings.map((w) => `<p class="note">${esc(w)}</p>`).join("")}<div class="chart-wrap">${lineChart([{ points: d.flows.map((f, i) => ({ x: i, y: f.total / 1000, label: dt(f.date) })) }], (v) => num(v, 1), "Денежные потоки сделки")}</div><p class="help">Платежи по датам, тыс.₽. Ниже — базовый сценарий. DF приводит будущий платёж к стоимости на дату среза. Если внутри периода менялись остаток или ставка, проценты складываются из нескольких интервалов.</p>${table(
        [
          ["Дата"],
          ["Дней", "num"],
          ["База"],
          ["Доля года", "num"],
          ["Тело, ₽", "num"],
          ["Проценты, ₽", "num"],
          ["Досрочно, ₽", "num"],
          ["Субсидия, ₽", "num"],
          ["Остаток, ₽", "num"],
          ["DF", "num"],
        ],
        d.flows.map(
          (f) =>
            `<tr><td>${dt(f.date)}</td><td class="num">${f.days}</td><td>${esc(f.basis)}</td><td class="num">${num(f.year_fraction, 6)}</td><td class="num">${num(f.principal, 2)}</td><td class="num">${num(f.interest, 2)}</td><td class="num">${num(f.prepayment, 2)}</td><td class="num">${num(f.subsidy, 2)}</td><td class="num">${num(f.balance, 2)}</td><td class="num">${num(f.df, 6)}</td></tr>`,
        ),
      )}<div class="dialog-actions"><a class="button" href="/api/export?kind=flows&id=${qs(meta.id)}&deal=${qs(id)}">Потоки CSV</a><a class="button" href="/api/export?kind=flows&id=${qs(meta.id)}&deal=${qs(id)}&format=xlsx">XLSX</a></div>`;
  } catch (e) {
    $("#dialog-content").insertAdjacentHTML(
      "beforeend",
      `<p class="error">${esc(e.message)}</p>`,
    );
  }
}
function editDeal(id) {
  const t = state.snapshot.trades.find((t) => t.deal_id === id);
  if (!t) return;
  const keys = [
    "current_principal_amt",
    "discriminator",
    "rate_type_cd",
    "interest_rate",
    "day_convention_cd",
    "maturity_dttm",
    "cpr",
    "payment",
    "regular_payment_rule_period_cd",
  ];
  const field = (k) => {
    const label = state.boot.labels[k] || k,
      v = t[k] ?? "";
    let control;
    if (k === "discriminator")
      control = `<select name="${k}">${options(Object.entries(typeNames), v)}</select>`;
    else if (k === "rate_type_cd")
      control = `<select name="${k}">${options(
        [
          ["FIXED", "Фиксированная"],
          ["FLOAT", "Плавающая"],
        ],
        v,
      )}</select>`;
    else if (k === "regular_payment_rule_period_cd") {
      const periods = [
        ["ENDDATE", "В конце срока"],
        ["1M", "Ежемесячно"],
        ["3M", "Раз в квартал"],
        ["6M", "Раз в полгода"],
        ["1Y", "Ежегодно"],
      ];
      if (v && !periods.some((p) => p[0] === v)) periods.push([v, v]);
      control = `<select name="${k}">${options(periods, v || "ENDDATE")}</select>`;
    } else if (k === "day_convention_cd")
      control = `<select name="${k}">${options(
        ["ACT/360", "ACT/365", "ACT/ACT ISDA"].map((x) => [x, x]),
        v,
      )}</select>`;
    else
      control = `<input name="${k}" value="${esc(v)}" type="${k.endsWith("_dttm") ? "date" : typeof v === "number" ? "number" : "text"}" ${typeof v === "number" ? 'step="any"' : ""}>`;
    return `<label class="field"><span>${esc(label)}</span>${control}</label>`;
  };
  modal(
    `<div class="dialog-head"><div><h2>Условия сделки ${esc(id)}</h2><p class="help">Номер сделки сохраняется. Меняйте один параметр, чтобы проверить его отдельное влияние. Ставки — доли: 0.15 = 15%. При переходе с платежа в конце срока на ANN/RGM предлагается ежемесячное погашение тела; период можно выбрать ниже.</p></div><button class="close quiet" data-action="close-modal" aria-label="Закрыть">×</button></div><form id="edit-form" data-id="${esc(id)}"><div class="grid">${keys.map(field).join("")}</div><details><summary>Остальные исходные условия</summary><div class="grid">${Object.keys(
      t,
    )
      .filter(
        (k) =>
          !keys.includes(k) &&
          ![
            "deal_id",
            "report_dttm",
            "deal_report_dttm",
            "currency_id",
            "id",
          ].includes(k),
      )
      .map(field)
      .join(
        "",
      )}</div></details><div class="dialog-actions"><button class="primary" type="submit">Сохранить условия</button><button type="button" data-action="close-modal">Отмена</button></div><div id="edit-error" role="alert" class="error space"></div></form>`,
  );
}

const actions = {
  async calculate() {
    const a = findSnapshot(state.previous),
      b = findSnapshot(state.current);
    if (!a || !b || a.date >= b.date)
      throw Error("Выберите две доступные даты: «было» раньше «стало»");
    notice("");
    state.explanation = null;
    await runJob(
      await api("/api/calculate", {
        previous: a.id,
        current: b.id,
        target: state.target,
        method: state.method,
        orders: state.orders,
      }),
      (r) => {
        state.result = r;
        notice("Расчёт завершён.", true);
      },
    );
  },
  async "preview-import"() {
    if (!state.file) state.file = await fileData($("#trades-file"));
    state.preview = await api("/api/import/preview", {
      ...state.file,
      sheet: $("#import-sheet").value || undefined,
    });
    render();
    $("#upload").open = true;
  },
  async "commit-import"() {
    if (!state.preview) throw Error("Сначала проверьте файл");
    const result = await api("/api/import/commit", {
      preview: state.preview.preview,
      name: $("#import-name").value,
      lineage: "imported-portfolio",
      accept_valid_rows: $("#accept-valid")?.checked || false,
    });
    state.scope = "imported-portfolio";
    state.current = state.preview.dates.at(-1);
    state.date = state.current;
    state.snapshot = null;
    state.result = null;
    state.preview = null;
    state.file = null;
    await refresh();
    await loadView();
    notice(
      `Загружено ${result.imported} строк; исключено с ошибками:${result.rejected}.`,
      true,
    );
  },
  async "single-value"() {
    const s = findSnapshot(state.date);
    if (!s) throw Error("Выберите доступную дату");
    const r = await api("/api/value?id=" + qs(s.id));
    modal(
      `<div class="dialog-head"><h2>Результат среза ${dt(state.date)}</h2><button class="close quiet" data-action="close-modal" aria-label="Закрыть">×</button></div><dl class="summary">${[
        ["NPV", r.npv],
        ["EC", r.ec],
        ["NII", r.nii],
      ]
        .map(
          ([k, v]) =>
            `<div><dt>${k}</dt><dd>${mil(v)} <small>млн ₽</small></dd></div>`,
        )
        .join("")}</dl>${table(
        [
          ["Сценарий"],
          ["NPV, млн ₽", "num"],
          ["dNPV, млн ₽", "num"],
          ["NII, млн ₽", "num"],
        ],
        r.scenarios.map(
          (s) =>
            `<tr><td>${esc(s.name || s.id)}</td><td class="num">${mil(s.npv)}</td><td class="num">${signed(s.dnpv)}</td><td class="num">${mil(s.nii)}</td></tr>`,
        ),
      )}`,
    );
  },
  async timeline() {
    await runJob(
      await api("/api/timeline", {
        snapshots: snapshots().map((s) => s.id),
        target: state.target,
      }),
      (r) => {
        state.timeline = r;
      },
    );
  },
  async "research-current"() {
    await runJob(
      await api("/api/research", {
        snapshots: snapshots().map((s) => s.id),
        target: $("#research-target").value,
        run: state.result?.id,
      }),
      (r) => {
        state.research = r;
        render();
        $("#research").open = true;
      },
    );
  },
  async "research-file"() {
    if (!state.researchFile) throw Error("Выберите таблицу");
    await runJob(
      await api("/api/research", {
        ...state.researchFile,
        target: $("#research-column").value,
        run: state.result?.id,
      }),
      (r) => {
        state.research = r;
        render();
        $("#research").open = true;
      },
    );
  },
  async "bind-curve"() {
    const s = findSnapshot(state.date);
    if (!s || !state.curveId) throw Error("Выберите срез и кривую");
    await api("/api/curve/bind", { snapshot: s.id, curve: state.curveId });
    notice("Кривая назначена срезу.", true);
  },
  async "bind-indicator"() {
    const s = findSnapshot(state.date);
    if (!s || !state.curveId) throw Error("Выберите срез и кривую");
    await api("/api/curve/bind", {
      snapshot: s.id,
      curve: state.curveId,
      indicator: true,
    });
    notice(
      "Кривая индикатора назначена. Режим прогноза выбирается в правилах расчёта.",
      true,
    );
  },
  async "import-curves"() {
    const f = await fileData($("#curve-file"));
    const r = await api("/api/curve/import", f);
    await refresh();
    state.curveId = r.ids.at(-1);
    state.date =
      state.boot.curves.find((c) => c.id === state.curveId)?.date || state.date;
    await loadView();
    notice("Кривые загружены. Назначьте нужную кривую срезу.", true);
  },
  async "moex-date"() {
    await runJob(await api("/api/moex", { dates: [state.date] }), async (r) => {
      await refresh();
      state.curveId = r.loaded.at(-1).id;
      await loadView();
      notice("Загружено кривых:" + r.loaded.length, true);
    });
  },
  async "moex-history"() {
    await runJob(
      await api("/api/moex", { dates: snapshots().map((s) => s.date) }),
      async (r) => {
        await refresh();
        await loadView();
        notice(
          "Загружено:" + r.loaded.length + "; ошибок:" + r.errors.length,
          true,
        );
      },
    );
  },
  async "market-history"() {
    await runJob(
      await api("/api/market-history", {
        end: state.date,
        report_dates: snapshots().map((s) => s.date),
      }),
      async (r) => {
        await refresh();
        state.curveId =
          r.loaded.find((c) => c.date === state.date)?.id || r.loaded.at(-1).id;
        await loadView();
        notice(
          "Сохранена рыночная история:" +
            dt(r.from) +
            " — " +
            dt(r.to) +
            ". Источник: Банк России.",
          true,
        );
      },
    );
  },
  async "import-fixings"() {
    const r = await api(
      "/api/fixings/import",
      await fileData($("#fixings-file")),
    );
    await refresh();
    render();
    notice("Загружено значений КС:" + r.count, true);
  },
  async cbr() {
    const dates = snapshots().map((s) => s.date);
    await runJob(
      await api("/api/cbr", {
        start: dates[0] || "2022-01-01",
        end: dates.at(-1) || state.date,
      }),
      async (r) => {
        await refresh();
        notice("История КС обновлена:значений" + r.count, true);
      },
    );
  },
  async reference() {
    await runJob(await api("/api/reference", {}), (r) => {
      state.reference = r;
    });
  },
  "prev-page"() {
    state.pageNum = Math.max(1, state.pageNum - 1);
    render();
  },
  "next-page"() {
    state.pageNum++;
    render();
  },
  "close-modal": closeModal,
  "import-errors"() {
    modal(
      `<div class="dialog-head"><h2>Ошибки исходных данных</h2><button class="close quiet" data-action="close-modal" aria-label="Закрыть">×</button></div><ul class="errors">${state.snapshot.rejected_rows.map((e) => `<li>Строка ${e.row}, сделка ${esc(e.deal_id)}:${esc(e.message)}</li>`).join("")}</ul>`,
    );
  },
};
document.addEventListener("click", async (e) => {
  const button = e.target.closest(
    "[data-action],[data-deal],[data-edit],[data-run],[data-local]",
  );
  if (!button) return;
  try {
    if (button.dataset.action) await actions[button.dataset.action]?.();
    else if (button.dataset.deal) await openDeal(button.dataset.deal);
    else if (button.dataset.edit) editDeal(button.dataset.edit);
    else if (button.dataset.run) {
      state.result = await api("/api/run?id=" + button.dataset.run);
      state.target = state.result.target;
      state.previous = state.result.previous_date;
      state.current = state.result.current_date;
      if (state.result.portfolio) state.scope = state.result.portfolio;
      state.explanation = null;
      location.hash = "analysis";
      render();
    } else if (button.dataset.local !== undefined) {
      const r = state.research.local[Number(button.dataset.local)];
      modal(
        `<div class="dialog-head"><h2>Объяснение прогноза ${esc(r.id)}</h2><button class="close quiet" data-action="close-modal" aria-label="Закрыть">×</button></div><p>Базовый прогноз:${num(r.baseline, 2)}. Прогноз:${num(r.prediction, 2)}. Факт:${num(r.actual, 2)}. Ошибка:${num(r.error, 2)}.</p>${table(
          [["Признак"], ["Вклад в прогноз", "num"]],
          r.effects.map(
            (f) =>
              `<tr><td>${esc(f.name)}</td><td class="num">${num(f.value, 2)}</td></tr>`,
          ),
        )}<p class="help">Базовый прогноз и SHAP-вклады дают прогноз модели. Ошибка до фактического результата показана отдельно.</p>`,
      );
    }
  } catch (err) {
    notice(err.message);
  }
});
document.addEventListener("submit", async (e) => {
  const form = e.target;
  if (!form.id) return;
  e.preventDefault();
  try {
    if (form.id === "generator-form") {
      const obj = Object.fromEntries(new FormData(form));
      state.generatorDraft = obj;
      for (const k in obj)
        if (!["date", "day_count", "next_day_count"].includes(k))
          obj[k] = Number(obj[k]);
      await runJob(await api("/api/generate", obj), async () => {
        state.scope = `synthetic-${obj.seed}-${obj.date}`;
        state.snapshot = null;
        state.result = null;
        await refresh();
        state.current = snapshots().at(-1)?.date;
        state.previous = snapshots().at(-2)?.date;
        state.date = state.current;
        await loadView();
        notice(
          "Синтетический портфель создан. Срезов: " + snapshots().length,
          true,
        );
      });
    } else if (form.id === "settings-form") {
      await api("/api/settings", {
        calculation: {
          annuity: $("#annuity").value,
          projection: $("#projection").value,
          floating_discount: $("#floating-discount").value,
          nii_months: Number($("#nii-months").value),
        },
      });
      await refresh();
      state.result = null;
      render();
      notice("Правила сохранены. Выполните новый расчёт.", true);
    } else if (form.id === "question-form") {
      if (!state.result) throw Error("Сначала выполните расчёт");
      const question = $("#question").value;
      state.question = question;
      await runJob(
        await api("/api/explain", {
          run: state.result.id,
          question: question || undefined,
        }),
        (r) => {
          state.explanation = r;
        },
      );
    } else if (form.id === "nodes-form") {
      const nodes = state.curve.nodes.map((n, i) => ({
        ...n,
        rate: Number(form.elements["node-" + i].value) / 100,
      }));
      const s = findSnapshot(state.date);
      const r = await api("/api/curve/edit", {
        curve: state.curveId,
        nodes,
        snapshot: s?.id,
      });
      await refresh();
      state.curveId = r.id;
      await loadView();
      notice("Пользовательская кривая сохранена.", true);
    } else if (form.id === "stress-form") {
      await api("/api/settings", {
        stress: Object.fromEntries(
          [...new FormData(form)].map(([k, v]) => [k, Number(v)]),
        ),
      });
      await refresh();
      await loadView();
      notice("Параметры стрессов сохранены.", true);
    } else if (form.id === "edit-form") {
      const changes = Object.fromEntries(
        [...new FormData(form)].map(([k, v]) => [k, v]),
      );
      await api("/api/snapshot/edit", {
        snapshot: state.snapshot.id,
        deal_id: form.dataset.id,
        changes,
      });
      closeModal();
      state.result = null;
      await loadView();
      notice("Условия сохранены. Другие сделки не изменены.", true);
    } else if (form.id === "query-form") {
      const r = await api("/api/query", { sql: $("#sql").value });
      $("#query-result").innerHTML =
        table(
          r.columns.map((k) => [esc(k)]),
          r.rows.map(
            (row) =>
              "<tr>" +
              row.map((v) => "<td>" + esc(v) + "</td>").join("") +
              "</tr>",
          ),
        ) +
        (r.truncated ? '<p class="help">Показаны первые 1000 строк.</p>' : "");
    } else if (form.id === "llm-form") {
      const config = {
        provider: $("#llm-provider").value,
        endpoint: $("#llm-endpoint").value,
        model: $("#llm-model").value,
      };
      if ($("#llm-key").value) config.api_key = $("#llm-key").value;
      await api("/api/settings", { llm: config });
      await refresh();
      render();
      notice("Провайдер объяснений сохранён.", true);
    }
  } catch (err) {
    if (form.id === "edit-form") $("#edit-error").textContent = err.message;
    else notice(err.message);
  }
});
document.addEventListener("change", async (e) => {
  const t = e.target;
  try {
    if (t.name === "discriminator" && t.closest("#edit-form")) {
      const period = t.form.elements.regular_payment_rule_period_cd;
      if (["ANN", "RGM"].includes(t.value) && period.value === "ENDDATE")
        period.value = "1M";
    } else if (t.id === "scope") {
      state.scope = t.value;
      state.previous = "";
      state.current = "";
      state.date = "";
      state.snapshot = null;
      state.curveId = "";
      state.result = null;
      state.timeline = null;
      selections();
      render();
      await loadView();
    } else if (["previous", "current"].includes(t.id)) {
      state[t.id] = t.value;
      state.result = null;
      state.explanation = null;
      render();
    } else if (["data-date", "curve-date"].includes(t.id)) {
      state.date = t.value;
      state.snapshot = null;
      state.curveId = "";
      render();
      await loadView();
    } else if (["target", "method", "orders"].includes(t.id)) {
      state[t.id] = t.id === "orders" ? Number(t.value) : t.value;
      state.result = null;
      render();
    } else if (t.id === "type-filter") {
      state.type = t.value;
      state.pageNum = 1;
      render();
    } else if (t.id === "curve-select") {
      state.curveId = t.value;
      state.curve = state.curveId
        ? await api("/api/curve?id=" + qs(state.curveId))
        : null;
      render();
    } else if (t.id === "curve-horizon") {
      state.curveHorizon = t.value;
      render();
    } else if (t.id === "curve-scenario") {
      state.scenario = t.value;
      render();
    } else if (t.id === "trades-file") {
      state.file = await fileData(t);
      state.preview = null;
    } else if (t.id === "research-target") {
      state.researchTarget = t.value;
    } else if (t.id === "research-column") {
      state.researchColumn = t.value;
    } else if (t.id === "research-file") {
      state.researchFile = await fileData(t);
      const r = await api("/api/table/preview", state.researchFile);
      state.researchProfile = r.profile;
      state.researchColumn =
        r.profile.fields.find((f) => f.kind === "number")?.key || "";
      render();
      $("#research").open = true;
    } else if (t.id === "project-file") {
      const file = t.files[0];
      if (!file) return;
      const project = JSON.parse(await file.text());
      await api("/api/project/import", { project });
      await refresh();
      state.snapshot = null;
      render();
      await loadView();
      notice("Полный проект загружен.", true);
    }
  } catch (err) {
    notice(err.message);
  }
});
let searchTimer;
document.addEventListener("input", (e) => {
  if (e.target.closest("#generator-form"))
    state.generatorDraft = Object.fromEntries(
      new FormData($("#generator-form")),
    );
  if (e.target.id === "question") state.question = e.target.value;
  if (e.target.id === "search") {
    state.search = e.target.value;
    state.pageNum = 1;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      const pos = e.target.selectionStart;
      render();
      $("#search")?.focus();
      $("#search")?.setSelectionRange(pos, pos);
    }, 170);
  }
});
$("#cancel").onclick = async () => {
  try {
    if (state.job) await api("/api/cancel", { job: state.job });
  } catch (e) {
    notice(e.message);
  }
};
$("#dialog").addEventListener("click", (e) => {
  if (e.target === $("#dialog")) closeModal();
});
window.addEventListener("hashchange", () =>
  navigate().catch((e) => notice(e.message)),
);
try {
  await refresh();
  await navigate();
} catch (e) {
  notice("Не удалось открыть локальный проект:" + e.message);
  $("#main").innerHTML =
    '<p class="empty">Проверьте, что приложение запущено через start.command, затем обновите страницу.</p>';
}
