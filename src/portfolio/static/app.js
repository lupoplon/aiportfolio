const viewMetricChoices = new Map();
let calculationFinished = Promise.resolve();
let finishCalculation;
const viewPeriods = new Map();
let chartMetrics = null;
let chartMetricsKey = null;
let anomalyOverlay = null;
const $ = (id) => document.getElementById(id);
let controls,
  categoryChoices = [],
  monitorNames = new Set(),
  generatedMonitorName = "",
  calculating = false,
  queuedPlan = null,
  catalog,
  session,
  plan,
  analysis,
  page = 0,
  busy = false,
  status;
const palette = [
  "#157363",
  "#c27b37",
  "#5679a1",
  "#965d89",
  "#8f9748",
  "#3c99a0",
  "#ba5656",
  "#6f6f99",
];
function node(tag, text, cls) {
  const n = document.createElement(tag);
  if (text !== undefined) n.textContent = text;
  if (cls) n.className = cls;
  return n;
}
function notify(message) {
  $("notification").textContent = message;
  $("notification").hidden = false;
  setTimeout(() => ($("notification").hidden = true), 8000);
}
async function api(path, options = {}) {
  const r = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...options.headers },
  });
  const data = await r.json();
  if (!r.ok)
    throw Error(
      typeof data.detail === "string"
        ? data.detail
        : JSON.stringify(data.detail),
    );
  // Display compatibility for archived result metadata; stored artifacts stay intact.
  function labels(value) {
    if (!value || typeof value !== 'object') return;
    for (const [key, item] of Object.entries(value)) {
      if (['title','selection_label','description'].includes(key) && typeof item === 'string')
        value[key] = item.replace(/плохой остаток/gi, 'сумма');
      else if (item && typeof item === 'object') labels(item);
    }
  }
  labels(data);
  return data;
}
function fieldSpec(name) {
  return Object.values(catalog.tables.loans.fields).find(
    (f) => f.name === name,
  );
}
function label(name) {
  return fieldSpec(name)?.title || name;
}

function numericField(field) {
  return ["INTEGER", "REAL", "MONEY"].includes(fieldSpec(field)?.type);
}
function monthLabel(value) {
  return (
    value.slice(0, 4) +
    " · " +
    new Intl.DateTimeFormat("ru-RU", {
      month: "long",
      timeZone: "UTC",
    }).format(new Date(value.slice(0, 7) + "-01T00:00:00Z"))
  );
}
function renderMonths() {
  $("displayPeriodLabel").textContent =
    plan.view === "calendar"
      ? "Отобразить срезы"
      : plan.view === "vintage"
        ? "Отобразить винтажи"
        : "Объединить винтажи";
  const months =
    controls?.months[plan.view === "segments" ? "vintage" : plan.view] || [];
  for (const [id, selected, empty] of [
    ["periodFrom", plan.period_from, "С начала истории"],
    ["periodTo", plan.period_to, "По последний месяц"],
  ]) {
    const value = selected?.slice(0, 7) || "";
    const available = [
      ...new Set([
        ...months.map((m) => m.slice(0, 7)),
        ...(value ? [value] : []),
      ]),
    ].sort();
    const any = node("option", empty);
    any.value = "";
    $(id).replaceChildren(
      any,
      ...available.map((month) => {
        const option = node("option", monthLabel(month));
        option.value = month;
        return option;
      }),
    );
    $(id).value = value;
  }
}
function groupDescription(group) {
  if (!group) return "";
  if (group.kind === "bands")
    return group.bands.map((b) => b.label).join(" / ");
  if (group.kind === "bucket") return "шаг " + group.width;
  return "";
}
function renderGroupChoices() {
  const makeChoice = (field) => {
    const selected = plan.groups.find((g) => g.field === field);
    const wrap = node(
      "span",
      undefined,
      "quick-group" + (selected ? " selected" : ""),
    );
    const button = node(
      "button",
      label(field) +
        (selected && groupDescription(selected)
          ? " · " + groupDescription(selected)
          : ""),
    );
    button.type = "button";
    button.setAttribute("aria-pressed", String(!!selected));
    button.title =
      label(field) +
      (groupDescription(selected) ? " · " + groupDescription(selected) : "") +
      (selected ? " · Убрать разрез" : " · Добавить разрез");
    button.onclick = () => {
      if (selected) plan.groups = plan.groups.filter((g) => g.field !== field);
      else {
        if (plan.groups.length >= controls.max_groups) {
          notify(
            "Можно выбрать до " +
              controls.max_groups +
              " разрезов одновременно.",
          );
          return;
        }
        const defaults = catalog.default_buckets[field];
        if (numericField(field) && !defaults) {
          openGroup(field);
          return;
        }
        plan.groups.push(
          defaults
            ? { field, kind: "bucket", ...defaults }
            : { field, kind: "category" },
        );
      }
      renderPlan();
      calculate();
    };
    wrap.append(button);
    if (numericField(field) || fieldSpec(field)?.type === "DATE") {
      const edit = node("button", "⚙");
      edit.type = "button";
      edit.title = "Настроить группы: " + label(field);
      edit.setAttribute("aria-label", edit.title);
      edit.onclick = () => openGroup(field);
      wrap.append(edit);
    }
    return wrap;
  };
  $("groupChoices").replaceChildren(
    ...catalog.dimensions.slice(0, 9).map(makeChoice),
  );
  const extra = catalog.dimensions.slice(9);
  $("moreGroups").hidden = !extra.length;
  $("extraGroupChoices").replaceChildren(...extra.map(makeChoice));
  const selected = plan.groups.filter((g) => extra.includes(g.field)).length;
  $("moreGroupsLabel").textContent =
    "Ещё " + extra.length + (selected ? " · выбрано " + selected : "");
}
function renderOriginationFilter() {
  const field = catalog.tables.loans.fields.origination_date.name;
  const filters = plan.filters.filter((f) => f.field === field);
  const lower = filters.find((f) => ["gte", "gt", "eq"].includes(f.op));
  const upper = filters.find((f) => ["lte", "lt", "eq"].includes(f.op));
  const shift = (value, days) => {
    const d = new Date(value + "T00:00:00Z");
    d.setUTCDate(d.getUTCDate() + days);
    return d.toISOString().slice(0, 10);
  };
  $("originFrom").value = lower
    ? shift(lower.value, lower.op === "gt" ? 1 : 0)
    : "";
  $("originTo").value = upper
    ? shift(upper.value, upper.op === "lt" ? -1 : 0)
    : "";
  for (const [id, dateId] of [
    ["originFromMonth", "originFrom"],
    ["originToMonth", "originTo"],
  ]) {
    const selected = $(dateId).value.slice(0, 7);
    const months = [
      ...new Set([
        ...(controls?.months.vintage || []).map((m) => m.slice(0, 7)),
        ...(selected ? [selected] : []),
      ]),
    ].sort();
    const empty = node("option", "Без ограничения");
    empty.value = "";
    $(id).replaceChildren(
      empty,
      ...months.map((month) => {
        const o = node("option", monthLabel(month));
        o.value = month;
        return o;
      }),
    );
    $(id).value = selected;
  }
}
function renderFilterEditor() {
  const field = $("filterField").value,
    spec = fieldSpec(field);
  if (!spec) return;
  const current = plan?.filters.filter((f) => f.field === field) || [];
  const categorical = spec.type === "TEXT";
  $("filterCategoryLabel").hidden = !categorical;
  $("filterCategory").disabled = !categorical;
  $("filterMode").disabled = categorical;
  $("filterMin").disabled = $("filterMax").disabled = categorical;
  $("filterModeLabel").hidden = categorical;
  $("filterRange").hidden = categorical;
  if (categorical) {
    categoryChoices = [...(controls?.fields[field]?.values || [])];
    if (!categoryChoices.includes(null)) categoryChoices.unshift(null);
    for (const condition of current) {
      if (condition.op === "eq" && !categoryChoices.includes(condition.value))
        categoryChoices.push(condition.value);
    }
    const any = node("option", "Любое значение");
    any.value = "";
    $("filterCategory").replaceChildren(
      any,
      ...categoryChoices.map((value, index) => {
        const option = node(
          "option",
          value === null ? "Не заполнено" : String(value),
        );
        option.value = String(index);
        return option;
      }),
    );
    const single =
      current.length === 1 && ["eq", "is_null"].includes(current[0].op);
    if (single)
      $("filterCategory").value = String(
        categoryChoices.indexOf(
          current[0].op === "is_null" ? null : current[0].value,
        ),
      );
    else if (current.length) {
      const keep = node("option", "Сохранить текущие условия");
      keep.value = "keep";
      $("filterCategory").append(keep);
      $("filterCategory").value = "keep";
    }
  } else {
    const presence = current.find((f) =>
      ["is_null", "not_null"].includes(f.op),
    );
    $("filterMode").value =
      presence && !current.some((f) => !["is_null", "not_null"].includes(f.op))
        ? presence.op
        : "range";
    $("filterRange").hidden = $("filterMode").value !== "range";
    $("filterMin").disabled = $("filterMax").disabled = $("filterRange").hidden;
    const minimum = current.find((f) => ["gt", "gte", "eq"].includes(f.op));
    const maximum = current.find((f) => ["lt", "lte", "eq"].includes(f.op));
    for (const [id, condition] of [
      ["filterMin", minimum],
      ["filterMax", maximum],
    ]) {
      $(id).type = numericField(field)
        ? "number"
        : spec.type === "DATE"
          ? "date"
          : "text";
      $(id).step =
        spec.type === "INTEGER" ? "1" : spec.type === "MONEY" ? "0.01" : "any";
      $(id).value = condition?.value ?? "";
      $(id).placeholder = numericField(field)
        ? "Без ограничения"
        : "ГГГГ-ММ-ДД";
    }
  }
}
function syncGroupInputs() {
  $("bucketInputs").hidden = $("groupKind").value !== "bucket";
  $("bandInputs").hidden = $("groupKind").value !== "bands";
}
function configureGroupField(field) {
  const existing = plan?.groups.find((g) => g.field === field);
  const kinds = numericField(field)
    ? [
        ["bucket", "Интервалы равной ширины"],
        ["bands", "Свои группы"],
        ["category", "По значениям"],
      ]
    : fieldSpec(field)?.type === "DATE"
      ? [
          ["bands", "Свои периоды"],
          ["category", "По значениям"],
        ]
      : [["category", "По значениям"]];
  $("groupKind").replaceChildren(
    ...kinds.map(([value, title]) => {
      const option = node("option", title);
      option.value = value;
      return option;
    }),
  );
  $("groupKind").closest("label").hidden = kinds.length === 1;
  $("groupKind").value = existing?.kind || kinds[0][0];
  const defaults = catalog.default_buckets[field];
  $("bucketWidth").value = existing?.width || defaults?.width || 100;
  $("bucketOrigin").value = existing?.origin ?? defaults?.origin ?? 0;
  $("bandRows").replaceChildren();
  if (existing?.kind === "bands") existing.bands.forEach((b) => addBand(b));
  else for (let i = 0; i < 3; i++) addBand();
  syncGroupInputs();
}
function openGroup(field = $("groupField").value) {
  $("groupField").value = field;
  configureGroupField(field);
  $("groupDialog").showModal();
}

function typed(name, value) {
  const type = fieldSpec(name)?.type;
  if (!value.trim()) return null;
  return ["REAL", "INTEGER", "MONEY"].includes(type)
    ? Number(value)
    : value.trim();
}
function fmt(value, unit) {
  if (value === null || value === undefined) return "—";
  if (typeof value !== "number") return String(value);
  return (
    new Intl.NumberFormat("ru-RU", {
      maximumFractionDigits: unit === "count" ? 0 : 2,
    }).format(
      ["ratio", "percentage_points"].includes(unit) ? value * 100 : value,
    ) + (unit === "ratio" ? "%" : unit === "percentage_points" ? " п.п." : "")
  );
}
function message(role, text, error = false) {
  const el = node(
    "div",
    undefined,
    "message " + role + (error ? " error" : ""),
  );
  el.append(
    node("small", role === "user" ? "Вы" : "Аналитик"),
    node("div", text),
  );
  $("messages").append(el);
  $("messages").scrollTop = $("messages").scrollHeight;
}
function filterSummary(condition) {
  const field = label(condition.field);
  const operator = {
    eq: "=", ne: "≠", gte: "≥", gt: ">", lte: "≤", lt: "<",
    in: "в списке", not_in: "вне списка",
    is_null: "не заполнено", not_null: "заполнено", outside_bands: "вне заданных интервалов",
  }[condition.op] || condition.op;
  const value = Array.isArray(condition.value) ? condition.value.join(", ") : condition.value;
  return field + " " + operator + (value != null && condition.op !== "outside_bands" ? " " + value : "");
}
function renderPlan() {
  document
    .querySelectorAll("[data-view]")
    .forEach((b) => b.classList.toggle("active", b.dataset.view === plan.view));
  renderMonths();
  $("topN").value = plan.top_n || "";
  $("contribution").checked = plan.contribution;
  $("matureOnly").checked = plan.mature_only;
  const availableMetrics = metricsForView(plan.view);
  const signature = JSON.stringify(availableMetrics.map(([id]) => id));
  if ($("metrics").dataset.signature !== signature) {
    $("metrics").replaceChildren();
    for (const [id, metric] of availableMetrics) {
      const l = node("label"),
        c = node("input");
      c.type = "checkbox";
      c.value = id;
      l.append(c, node("span", metric.title));
      $("metrics").append(l);
    }
    $("metrics").dataset.signature = signature;
  }
  const selectedMetrics = plan.metrics;
  for (const checkbox of $("metrics").querySelectorAll("input"))
    checkbox.checked = selectedMetrics.includes(checkbox.value);
  $("metricCount").textContent = selectedMetrics.length;
  renderGroupChoices();
  renderOriginationFilter();
  $("filterChips").replaceChildren();
  for (let i = 0; i < plan.filters.length; i++) {
    const f = plan.filters[i],
      chip = node(
        "span",
        filterSummary(f),
        "chip",
      );
    const b = node("button", "×");
    if (f.op === "outside_bands") {
      const intervals = [];
      for (let index = 0; index < f.value.length; index += 2) {
        const lower = f.value[index], upper = f.value[index + 1];
        intervals.push((lower === null ? "(" : "[") + (lower ?? "−∞") + ", " + (upper ?? "+∞") + ")");
      }
      chip.title = "Исключены интервалы: " + intervals.join(", ");
    }
    b.type = "button";
    b.title = "Удалить условие";
    b.onclick = () => {
      plan.filters.splice(i, 1);
      renderPlan();
      calculate();
    };
    chip.append(b);
    $("filterChips").append(chip);
  }
  $("filterCount").textContent = plan.filters.length || "";
  renderFilterEditor();
  populateRiskActions();
  populateResearchTools();
  suggestMonitorName();
}
function rememberViewMetrics() {
  if (!session || !plan) return;
  viewMetricChoices.set(session.id+':'+plan.view,[...plan.metrics]);
  try {localStorage.setItem('portfolio_metrics:'+session.id+':'+plan.view, JSON.stringify(plan.metrics));} catch {}
}
function accept(result, toolResult = null) {
  if (result.plan) {
    plan = structuredClone(result.plan);
    session.plan = structuredClone(result.plan);
    rememberViewMetrics();
  }
  if (result.session_revision !== undefined)
    session.revision = result.session_revision;
  if (Array.isArray(result.chart_metrics)) {
    chartMetrics = [...result.chart_metrics];
    chartMetricsKey = "portfolio_chart:"+session.id+":"+plan.view;
    try {localStorage.setItem(chartMetricsKey,JSON.stringify({metrics:chartMetrics,updatedAt:Date.now()}));} catch {}
  }
  renderPlan();
  if (result.kind === "analysis") {
    anomalyOverlay = null;
    analysis = result.analysis;
    page = 0;
    renderAnalysis();
  } else if (result.kind === "sql") {
    extra("Проверка данных · SQL", result.data);
  } else if (result.kind === "knowledge") {
    extra("Найденная методика", result.sources);
  } else if (result.kind === "anomaly") {
    anomalyOverlay = result.report
      ? { report: result.report, plan: JSON.stringify(plan) }
      : null;
    if (result.report?.analysis) {
      analysis = result.report.analysis;
      page = 0;
      renderAnalysis();
    } else renderChart();
    extra("Проверка аномалий", result.report || result.reports || result.rules);
  }
  if (result.kind === "comparison")
    extra(
      "Изменение показателей · " +
        result.data.from.slice(0, 7) +
        " → " +
        result.data.to.slice(0, 7),
      result.data,
    );
  if (['sample','discover_segments','consecutive_deterioration','early_warning','partner_diagnostics','segment','monitor_rule','economic_availability'].includes(result.kind)) renderOperator(result.kind, result.data, toolResult);
  loadPortfolioAlerts().catch(e => notify(e.message));
  if (result.kind==='monitor_rule'||result.data?.monitor_draft)refreshMonitors().catch(e=>notify(e.message));
  if (result.usage_warning) notify(result.usage_warning);
  if (result.message)
    message("assistant", result.message, result.kind === "error");
}
async function calculate() {
  if (!session || !status.data.coverage) return;
  const desired = structuredClone(plan);
  desired.metrics = [...$("metrics").querySelectorAll("input:checked")].map(
    (c) => c.value,
  );
  desired.period_from = $("periodFrom").value
    ? $("periodFrom").value + "-01"
    : null;
  desired.period_to = $("periodTo").value ? $("periodTo").value + "-01" : null;
  desired.top_n = $("topN").value ? Number($("topN").value) : null;
  desired.contribution = $("contribution").checked;
  desired.mature_only = $("matureOnly").checked;
  // Keep the visible controls authoritative while a previous request is running.
  plan = desired;
  if (calculating) {
    queuedPlan = desired;
    return;
  }
  calculating = true;
  calculationFinished = new Promise(resolve => finishCalculation = resolve);
  const activeSession = session.id;
  let next = desired;
  try {
    while (next) {
      try {
        const result = await api("/api/analyze", {
          method: "POST",
          body: JSON.stringify({
            session_id: session.id,
            revision: session.revision,
            plan: next,
          }),
        });
        if (session.id !== activeSession) break;
        if (queuedPlan) {
          session.plan = structuredClone(result.plan);
          session.revision = result.session_revision;
        } else accept(result);
      } catch (e) {
        if (session.id !== activeSession) break;
        if (!queuedPlan) {
          plan = structuredClone(session.plan);
          renderPlan();
          notify(e.message);
        }
      }
      next = queuedPlan;
      queuedPlan = null;
    }
  } finally {
    calculating = false;
    queuedPlan = null;
    finishCalculation?.();
  }
}
async function refreshStatus() {
  status = await api("/api/status");
  $("mvpOperations").hidden = !status.mvp_enabled;
  controls = await api("/api/controls");
  $("dataStatus").textContent = status.data.coverage
    ? "Данные по " + status.data.coverage
    : "Нет данных";
  $("modelStatus").textContent = status.model_available
    ? status.model + " · ключ настроен"
    : "Для диалога настройте выбранный LLM_MODE и его ключ в .env. Таблицы и управление анализом работают без модели.";
  $("modelStatus").style.color = status.model_available ? "#157363" : "";
  $("emptyState").hidden = !!status.data.coverage;
}
async function refreshSessions() {
  const list = await api("/api/sessions");
  $("sessions").replaceChildren(
    ...list.map((x) => {
      const o = node("option", "Диалог " + x.id.slice(0, 6));
      o.value = x.id;
      return o;
    }),
  );
  if (session) $("sessions").value = session.id;
}
async function newSession() {
  chartMetrics = null;
  $("extraPanel").hidden = true;
  session = await api("/api/sessions", { method: "POST" });
  plan = structuredClone(session.plan);
  analysis = session.analysis;
  $("messages").replaceChildren();
  message(
    "assistant",
    analysis ? "Открыт обзор портфеля. Можно уточнить разрез, период или метрики." : "Портфель пока не загружен. Выберите ZIP с данными или пример из справки по загрузке.",
  );
  renderPlan();
  if (analysis) renderAnalysis();
  else $("analysisPanel").hidden = true;
  await refreshSessions();
  localStorage.setItem("portfolio_session", session.id);
}
function renderAnalysis() {
  $("analysisPanel").hidden = false;
  $("emptyState").hidden = true;
  $("resultMeta").textContent =
    "Расчёт по данным на " + analysis.coverage +
    (status?.data.snapshot_id && analysis.snapshot_id !== status.data.snapshot_id ? " · Есть новая выгрузка — нажмите «Обновить анализ»" : "");
  $("scope").textContent =
    (plan.view === "segments"
      ? "Сегменты · окно выдач"
      : plan.view === "calendar"
        ? "Отчётный месяц"
        : (analysis.columns.find(c=>c.id==="period")?.title || "Месяц выдачи")) +
    " · " +
    (plan.filters.length
      ? plan.filters
          .map(filterSummary)
          .join(" · ")
      : "Весь портфель");
  const metrics = analysis.columns.filter(
    (c) => !["date", "category"].includes(c.unit),
  );
  $("warnings").replaceChildren(
    ...(analysis.warnings || []).map((w) => node("p",
      w === "CLEANED_POPULATION_PARTIAL"
        ? "Расчёт по очищенной базе: часть основных данных исключена или неизвестна. Улучшение риска не подтверждено."
        : w)),
  );
  const savedChartKey = "portfolio_chart:" + session.id + ":" + plan.view;
  if (chartMetricsKey !== savedChartKey || chartMetrics === null) {
    chartMetricsKey = savedChartKey;
    chartMetrics = null;
    try {
      const saved = JSON.parse(localStorage.getItem(savedChartKey));
      if (
        saved &&
        Date.now() - saved.updatedAt < 150 * 86400000 &&
        Array.isArray(saved.metrics) &&
        saved.metrics.every((id) => typeof id === "string")
      )
        chartMetrics = saved.metrics;
      else localStorage.removeItem(savedChartKey);
    } catch {
      /* Unavailable or invalid browser storage must not block analysis. */
    }
  }
  if (chartMetrics === null)
    chartMetrics = [
      metrics.find((c) => c.id === plan.rank_metric)?.id ||
        metrics.find((c) => c.unit === "ratio")?.id ||
        metrics[0]?.id,
    ].filter(Boolean);
  chartMetrics = chartMetrics.filter((id) => metrics.some((c) => c.id === id));
  try {
    localStorage.setItem(
      savedChartKey,
      JSON.stringify({ metrics: chartMetrics, updatedAt: Date.now() }),
    );
  } catch {
    /* Keep the current selection in memory. */
  }
  $("chartControls").replaceChildren(
    ...metrics.map((c) => {
      const row = node("span", undefined, "chart-metric-control");
      const active = chartMetrics.includes(c.id);
      const toggle = node("button", active ? "−" : "+");
      toggle.type = "button";
      toggle.title =
        (active ? "Убрать с графика: " : "Добавить на график: ") + c.title;
      toggle.setAttribute("aria-label", toggle.title);
      toggle.setAttribute("aria-pressed", String(active));
      toggle.onclick = () => {
        chartMetrics = active
          ? chartMetrics.filter((id) => id !== c.id)
          : [...chartMetrics, c.id];
        renderAnalysis();
      };
      const only = node("button", "◎");
      only.type = "button";
      only.title = "Показать только: " + c.title;
      only.setAttribute("aria-label", only.title);
      only.onclick = () => {
        chartMetrics = [c.id];
        if (plan.view === "segments" && plan.metrics.includes(c.id)) {
          plan.rank_metric = c.id;
          calculate();
        }
        renderAnalysis();
      };
      row.append(node("span", c.title), toggle, only);
      return row;
    }),
  );
  renderTable();
  renderChart();
}
function segmentKey(row) {
  return JSON.stringify(plan.groups.map((group) => row[group.field] ?? null));
}
function segmentLabel(row) {
  return (
    plan.groups.map((group) => fmt(row[group.field], "category")).join(" × ") ||
    "Портфель"
  );
}
function segmentColors() {
  const colors = new Map();
  for (const row of analysis.rows) {
    const key = segmentKey(row);
    if (!colors.has(key))
      colors.set(key, palette[colors.size % palette.length]);
  }
  return colors;
}
function periodGroups(rows) {
  const groups = new Map();
  for (const row of rows) {
    if (!groups.has(row.period)) groups.set(row.period, []);
    groups.get(row.period).push(row);
  }
  return [...groups.values()];
}
function tablePages() {
  const pages = [];
  const groups = plan.groups.length
    ? periodGroups(analysis.rows)
    : analysis.rows.map((row) => [row]);
  let current = [];
  for (const group of groups) {
    if (current.length && current.length + group.length > 100) {
      pages.push(current);
      current = [];
    }
    current.push(...group);
  }
  if (current.length) pages.push(current);
  return pages.length ? pages : [[]];
}
function renderTable() {
  const pages = tablePages();
  page = Math.max(0, Math.min(page, pages.length - 1));
  let columns = analysis.columns, rows = pages[page], colors = null;
  if (plan.view === "segments") {
    const metrics = columns.filter(col => col.unit !== "category");
    columns = [
      {id: "segment_display", title: "Сегмент", unit: "category"},
      ...metrics.map(col => ({...col, title: metricColumnTitle(col)})),
    ];
    rows = rows.map(row => ({...row, segment_display: segmentLabel(row)}));
  } else if (plan.groups.length) {
    colors = segmentColors();
  }
  $("table").replaceChildren(table(columns, rows, colors, Boolean(plan.groups.length)));
  $("rowCount").textContent = analysis.rows.length + " строк";
  $("pageLabel").textContent = page + 1 + " / " + pages.length;
  $("prevPage").disabled = page === 0;
  $("nextPage").disabled = page === pages.length - 1;
}
function table(cols, rows, segments = null, groupPeriods = false) {
  const t = node("table"),
    head = node("tr");
  for (const col of cols) head.append(node("th", col.title || col.id));
  const thead = node("thead");
  thead.append(head);
  t.append(thead);
  const grouped = groupPeriods && cols.some((col) => col.id === "period");
  const blocks = grouped ? periodGroups(rows) : [rows];
  for (const block of blocks) {
    const tbody = node("tbody");
    if (grouped) tbody.classList.add("period-block");
    for (const [index, row] of block.entries()) {
      const tr = node("tr");
      if (segments) {
        tr.classList.add("segment-row");
        tr.style.setProperty("--segment-color", segments.get(segmentKey(row)));
        tr.title = "Сегмент: " + segmentLabel(row);
      }
      for (const col of cols) {
        const periodCell = grouped && col.id === "period";
        if (periodCell && index > 0) continue;
        const cell = node(
          periodCell ? "th" : "td",
          periodCell ? monthLabel(row.period) : fmt(row[col.id], col.unit),
        );
        if (periodCell) {
          cell.classList.add("period-cell");
          cell.rowSpan = block.length;
          cell.scope = "rowgroup";
          cell.title =
            (plan.view === "vintage" ? "Винтаж: " : "Отчётный месяц: ") +
            monthLabel(row.period) +
            " · сегментов: " +
            block.length;
        }
        if (segments && plan.groups.some((group) => group.field === col.id)) {
          cell.classList.add("segment-cell");
          cell.replaceChildren(
            node("span", fmt(row[col.id], col.unit), "segment-badge"),
          );
        }
        const evidence = row._evidence?.[col.id];
        if (evidence) {
          cell.title = "Расчёт по доступным наблюдениям выбранной группы";
          if (evidence.status === "PRELIMINARY") {
            cell.classList.add("preliminary");
            cell.append(node("span", " *"));
          }
        }
        tr.append(cell);
      }
      tbody.append(tr);
    }
    t.append(tbody);
  }
  return t;
}
function unitLabel(unit) {
  return {RUB: "₽", ratio: "%", count: "шт.", percentage_points: "п.п."}[unit] || "";
}
function metricColumnTitle(column) {
  const unit = unitLabel(column.unit);
  return unit ? column.title + ", " + unit : column.title;
}
function renderSegmentChart(source, ids, units, scales) {
  if (!source.rows.length) {
    $("chart").append(node("p", "Нет доступных значений.", "muted"));
    return;
  }
  const columns = ids.map(id => source.columns.find(column => column.id === id)).filter(Boolean);
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const head = 22 * units.length + 10;
  const minimumRowHeight = Math.max(38, columns.length * 23 + 12);
  const left = 240, width = 600;
  const x = (value, unit) => {
    const {min, max} = scales.get(unit);
    return left + width * (value - min) / (max - min);
  };
  function add(tag, attributes, text, parent = svg) {
    const element = document.createElementNS(svg.namespaceURI, tag);
    for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
    if (text !== undefined) element.textContent = text;
    parent.append(element);
    return element;
  }
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", "Метрики по сегментам");
  svg.classList.add("segment-chart");
  svg.setAttribute("viewBox", "0 0 1000 " + (head + minimumRowHeight * source.rows.length));
  $("chart").append(svg);
  units.forEach((unit, index) => {
    const {min, max} = scales.get(unit);
    const y = 17 + 22 * index;
    add("text", {x: 8, y, "font-size": 12}, unitLabel(unit) || "Значение");
    for (const [value, anchor] of [[min, "start"], [max, "end"]]) {
      add("text", {x: x(value, unit), y, "font-size": 12, "text-anchor": anchor}, fmt(value, unit));
    }
    add("line", {x1: left, x2: left + width, y1: y + 3, y2: y + 3, stroke: "#d8e6e0"});
  });
  let y = head;
  for (const row of source.rows) {
    const segment = segmentLabel(row);
    const group = add("g", {"aria-label": segment});
    const labelBox = add("foreignObject", {x: 8, y: y + 6, width: 216, height: minimumRowHeight, "data-segment-label": ""}, undefined, group);
    const text = node("div", segment, "segment-chart-label");
    labelBox.append(text);
    const rowHeight = Math.max(minimumRowHeight, text.scrollHeight + 12);
    labelBox.setAttribute("height", rowHeight - 8);
    add("line", {x1: 8, x2: 990, y1: y + rowHeight, y2: y + rowHeight, stroke: "#edf1ef"}, undefined, group);
    columns.forEach((col, metricIndex) => {
      const value = row[col.id], top = y + 6 + metricIndex * 23;
      const color = palette[metricIndex % palette.length];
      if (Number.isFinite(value)) {
        const zero = x(0, col.unit), end = x(value, col.unit);
        const bar = add("rect", {x: Math.min(zero, end), y: top, width: Math.abs(end - zero), height: 17, fill: color, "data-metric": col.id}, undefined, group);
        bar.dataset.chartTooltip = segment + " · " + metricColumnTitle(col) + ": " + fmt(value, col.unit);
      }
      add("text", {x: 853, y: top + 13, "font-size": 12, fill: color}, fmt(value, col.unit), group);
    });
    y += rowHeight;
  }
  svg.setAttribute("viewBox", "0 0 1000 " + y);
  for (const [index, col] of columns.entries()) {
    const item = node("span");
    const dot = node("span", "", "dot");
    dot.style.background = palette[index % palette.length];
    item.append(dot, metricColumnTitle(col));
    $("legend").append(item);
  }
}
function renderChart() {
  $("chart").replaceChildren();
  $("legend").replaceChildren();
  const ids = chartMetrics ?? [];
  if (!ids.length) {
    $("chart").append(
      node("p", "Добавьте метрики на график кнопкой +.", "muted"),
    );
    return;
  }
  const source =
    anomalyOverlay?.plan === JSON.stringify(plan) &&
    anomalyOverlay.report.chart_analysis
      ? anomalyOverlay.report.chart_analysis
      : analysis;
  const units = [
    ...new Set(ids.map((id) => source.columns.find((c) => c.id === id)?.unit)),
  ];
  const scales = new Map();
  for (const unit of units) {
    const values = [0];
    for (const id of ids.filter(
      (id) => source.columns.find((c) => c.id === id)?.unit === unit,
    )) {
      const totals = new Map();
      for (const row of source.rows) {
        if (!Number.isFinite(row[id])) continue;
        values.push(row[id]);
        if (
          plan.view !== "segments" && plan.groups.length &&
          ["amount", "count", "bad_amount", "bad_count"].includes(
            catalog.metrics[id]?.op,
          )
        ) {
          const t = totals.get(row.period) || [0, 0];
          t[row[id] >= 0 ? 0 : 1] += row[id];
          totals.set(row.period, t);
        }
      }
      for (const pair of totals.values()) values.push(...pair);
      if (
        anomalyOverlay?.plan === JSON.stringify(plan) &&
        anomalyOverlay.report.rule?.metric === id
      ) {
        if (
          ["gt", "gte", "lt", "lte", "crosses_above", "crosses_below"].includes(
            anomalyOverlay.report.rule.op,
          ) &&
          Number.isFinite(anomalyOverlay.report.rule.threshold)
        )
          values.push(anomalyOverlay.report.rule.threshold);
        for (const r of anomalyOverlay.report.chart || [])
          if (source.rows.some((p) => p.period === r.date))
            for (const key of ["lower", "upper"])
              if (Number.isFinite(r[key])) values.push(r[key]);
      }
    }
    scales.set(unit, {
      min: Math.min(...values) * 1.15,
      max: Math.max(...values) * 1.15 || 1,
    });
  }
  if (plan.view === "segments") {
    renderSegmentChart(source, ids, units, scales);
    $("chartTooltip").hidden = true;
    return;
  }
  ids.forEach((id, index) => renderMetricChart(id, index, ids, units, scales));
  const combinedChart = $("chart").querySelector("svg");
  if (combinedChart) {
    combinedChart.dataset.chartUnits = JSON.stringify(units);
    combinedChart.setAttribute("aria-label", ids.map(id => source.columns.find(c => c.id === id)?.title || id).join(", ") + (plan.view === "segments" ? " по сегментам" : " по месяцам"));
  }
  for (const title of $("chart").querySelectorAll("svg title")) {
    title.parentElement.dataset.chartTooltip = title.textContent;
    title.remove();
  }
  $("chartTooltip").hidden = true;
  if (plan.view !== "segments") {
    for (const svg of $("chart").querySelectorAll("svg")) {
    const unitIds = ids;
    const dates = [...new Set(source.rows.map((r) => r.period))].sort();
    const right = 24 + Math.max(0, units.length - 1) * 95;
    const width = (1000 - 78 - right) / Math.max(1, dates.length);
    if (svg)
      dates.forEach((date, i) => {
        const hit = document.createElementNS(
          "http://www.w3.org/2000/svg",
          "rect",
        );
        hit.setAttribute("x", 78 + i * width);
        hit.setAttribute("y", 18);
        hit.setAttribute("width", width);
        hit.setAttribute("height", 227);
        hit.setAttribute("fill", "transparent");
        hit.dataset.chartTooltip = source.rows
          .filter((r) => r.period === date)
          .map((row) => {
            const heading = plan.groups.length ? segmentLabel(row) + "\n" : "";
            return (
              heading +
              unitIds
                .map((mid) => {
                  const c = source.columns.find((c) => c.id === mid);
                  return c.title + ": " + fmt(row[mid], c.unit);
                })
                .join("\n")
            );
          })
          .join("\n\n");
        svg.append(hit);
      });
    }
  }
}
function renderMetricChart(id, metricIndex, ids, units, scales) {
  const source =
    anomalyOverlay?.plan === JSON.stringify(plan) &&
    anomalyOverlay.report.chart_analysis
      ? anomalyOverlay.report.chart_analysis
      : analysis;
  const col = source.columns.find((c) => c.id === id);
  if (!col || !source.rows.length) {
    $("chart").append(node("p", "Нет доступных значений.", "muted"));
    return;
  }
  const series = new Map();
  for (const row of source.rows) {
    const key = segmentKey(row);
    if (!series.has(key)) series.set(key, []);
    series.get(key).push(row);
  }
  if (series.size > 12) {
    $("chart").append(
      node(
        "p",
        "Больше 12 линий: выберите Top N или сузьте сегмент. Полная таблица доступна ниже.",
        "muted",
      ),
    );
    return;
  }
  const dates = [...new Set(source.rows.map((r) => r.period))].sort(),
    values = source.rows
      .map((r) => r[id])
      .filter((x) => x !== null && Number.isFinite(x));
  if (!values.length) {
    $("chart").append(
      node("p", "Показатель недоступен: причины указаны в таблице.", "muted"),
    );
    return;
  }
  const overlay =
    anomalyOverlay?.plan === JSON.stringify(plan) &&
    anomalyOverlay.report.rule?.metric === id
      ? anomalyOverlay.report.chart || []
      : [];
  for (const row of overlay) {
    if (dates.includes(row.date))
      for (const key of ["lower", "upper", "mean"])
        if (Number.isFinite(row[key])) values.push(row[key]);
  }
  const threshold =
    anomalyOverlay?.plan === JSON.stringify(plan) &&
    anomalyOverlay.report.rule?.metric === id &&
    ["gt", "gte", "lt", "lte", "crosses_above", "crosses_below"].includes(
      anomalyOverlay.report.rule.op,
    )
      ? anomalyOverlay.report.rule.threshold
      : null;
  if (Number.isFinite(threshold)) values.push(threshold);
  const m = catalog.metrics[id],
    bars =
      m?.op === "amount" ||
      m?.op === "count" ||
      m?.op === "bad_amount" ||
      m?.op === "bad_count" ||
      id.endsWith(":contribution"),
    stacked = bars && plan.groups.length > 0,
    totals = new Map(dates.map((date) => [date, { positive: 0, negative: 0 }]));
  if (stacked) {
    for (const row of source.rows) {
      if (!Number.isFinite(row[id])) continue;
      const total = totals.get(row.period);
      total[row[id] >= 0 ? "positive" : "negative"] += row[id];
    }
  }
  const W = 1000,
    H = 290,
    L = 78,
    R = 24 + Math.max(0, units.length - 1) * 95,
    T = 18,
    B = 45,
    max = scales.get(col.unit).max,
    min = scales.get(col.unit).min,
    sx = (d) =>
      L + ((dates.indexOf(d) + 0.5) * (W - L - R)) / Math.max(1, dates.length),
    sy = (v) => H - B - ((v - min) / (max - min)) * (H - B - T);
  const ns = "http://www.w3.org/2000/svg",
    svg = document.createElementNS(ns, "svg");
  svg.dataset.chartUnit = col.unit;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", col.title + " по месяцам");
  const elem = (tag, attrs, text) => {
    const e = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, String(v));
    if (text !== undefined) e.textContent = text;
    svg.append(e);
    return e;
  };
  const unitIndex = units.indexOf(col.unit);
  const drawAxis =
    ids.find(
      (mid) => source.columns.find((c) => c.id === mid)?.unit === col.unit,
    ) === id;
  if (drawAxis)
    elem(
      "text",
      {
        x: unitIndex ? W - R + 10 + (unitIndex - 1) * 95 : L,
        y: 12,
        "data-axis-unit": col.unit,
        "font-size": 10,
      },
      ({RUB:"₽",ratio:"%",count:"шт."}[col.unit]||col.unit),
    );
  for (let i = 0; drawAxis && i < 5; i++) {
    const v = min + ((max - min) * i) / 4,
      y = sy(v);
    if (unitIndex === 0) elem("line", { x1: L, y1: y, x2: W - R, y2: y, stroke: "#e9eeec" });
    elem(
      "text",
      {
        x: unitIndex ? W - R + 10 + (unitIndex - 1) * 95 : L - 10,
        y: y + 4,
        "text-anchor": unitIndex ? "start" : "end",
        fill: "#7b8b89",
        "font-size": 10,
      },
      fmt(v, col.unit),
    );
  }
  if (metricIndex === 0)
    dates.forEach((d, i) => {
      if (i % Math.max(1, Math.ceil(dates.length / 10)) === 0)
        elem(
          "text",
          {
            x: sx(d),
            y: H - 16,
            "text-anchor": "middle",
            fill: "#7b8b89",
            "font-size": 10,
          },
          d.slice(0, 7),
        );
    });
  // The core computes the historical mean and confidence bounds per segment.
  const metricColorIndex = Math.max(0, (chartMetrics||ids).indexOf(id));
  let bandIndex = metricColorIndex * series.size;
  for (const points of series.values()) {
    const color = palette[bandIndex++ % palette.length];
    const bounds = overlay.filter(
      (r) =>
        dates.includes(r.date) &&
        plan.groups.every((g) => r.groups[g.field] === points[0][g.field]),
    );
    let previous = null;
    for (const row of bounds) {
      if (![row.lower, row.upper, row.mean].every(Number.isFinite)) {
        previous = null;
        continue;
      }
      if (
        previous &&
        dates.indexOf(row.date) === dates.indexOf(previous.date) + 1
      ) {
        elem("polygon", {
          points: [
            [previous.date, previous.lower],
            [previous.date, previous.upper],
            [row.date, row.upper],
            [row.date, row.lower],
          ]
            .map(([d, v]) => `${sx(d)},${sy(v)}`)
            .join(" "),
          fill: color,
          opacity: 0.14,
        });
        for (const key of ["lower", "upper", "mean"])
          elem("line", {
            x1: sx(previous.date),
            y1: sy(previous[key]),
            x2: sx(row.date),
            y2: sy(row[key]),
            stroke: color,
            "stroke-width": key === "mean" ? 1.8 : 1,
            "stroke-dasharray": key === "mean" ? "6 3" : "2 3",
          });
      }
      const dot = elem("circle", {
        cx: sx(row.date),
        cy: sy(row.mean),
        r: 2,
        fill: color,
      });
      const title = document.createElementNS(ns, "title");
      title.textContent = `Среднее: ${fmt(row.mean, col.unit)}; 95% ДИ: ${fmt(row.lower, col.unit)} — ${fmt(row.upper, col.unit)}`;
      dot.append(title);
      previous = row;
    }
  }
  if (overlay.length)
    $("legend").append(
      node(
        "span",
        "Пунктир — среднее; заливка — 95% ДИ среднего по предыдущим 12 месяцам. При неполной истории область не строится.",
      ),
    );
  if (Number.isFinite(threshold)) {
    elem("line", {
      x1: L,
      y1: sy(threshold),
      x2: W - R,
      y2: sy(threshold),
      stroke: "#c03a38",
      "stroke-width": 2,
      "stroke-dasharray": "7 4",
    });
    $("legend").append(node("span", "Порог: " + fmt(threshold, col.unit)));
  }
  const barIds = ids.filter(mid => ['amount','count','bad_amount','bad_count'].includes(catalog.metrics[mid]?.op) || mid.endsWith(':contribution'));
  const barSlot = Math.min(52, ((W - L - R) / Math.max(1, dates.length)) * 0.82) / Math.max(1, barIds.length);
  const barOffset = (barIds.indexOf(id) - (barIds.length - 1) / 2) * barSlot;
  const stackLevels = new Map();
  let si = metricColorIndex * series.size;
  for (const points of series.values()) {
    const color = palette[si % palette.length];
    const displayKey =
      col.title + (plan.groups.length ? " · " + segmentLabel(points[0]) : "");
    for (let i = 0; i < points.length; i++) {
      const p = points[i];
      if (p[id] === null) continue;
      const x = sx(p.period),
        y = sy(p[id]);
      if (bars) {
        const width = barSlot * 0.88;
        let base = 0,
          end = p[id];
        if (stacked) {
          const levels = stackLevels.get(p.period) || {
            positive: 0,
            negative: 0,
          };
          const side = p[id] >= 0 ? "positive" : "negative";
          base = levels[side];
          end = base + p[id];
          levels[side] = end;
          stackLevels.set(p.period, levels);
        }
        const baseY = sy(base),
          endY = sy(end);
        const rect = elem("rect", {
          x: x + barOffset - width / 2,
          "data-metric": id,
          "data-period": p.period,
          y: Math.min(baseY, endY),
          width,
          height: Math.abs(baseY - endY),
          fill: color,
          opacity: 0.85,
        });
        const title = document.createElementNS(ns, "title");
        title.textContent =
          displayKey + " · " + p.period + " · " + fmt(p[id], col.unit);
        rect.append(title);
      } else {
        if (i && points[i - 1][id] !== null) {
          const prev = points[i - 1],
            preliminary = [prev, p].some(
              (row) => row._evidence?.[id]?.status === "PRELIMINARY",
            );
          elem("line", {
            x1: sx(prev.period),
            y1: sy(prev[id]),
            x2: x,
            y2: y,
            stroke: color,
            "stroke-width": 2.3,
            "stroke-dasharray": preliminary ? "5 4" : "none",
          });
        }
        const breached = anomalyOverlay?.report.rows?.some(
          (r) =>
            r.flag === true &&
            r.date === p.period &&
            plan.groups.every((g) => r.groups[g.field] === p[g.field]),
        );
        const dot = elem("circle", {
          cx: x,
          cy: y,
          r: breached ? 5 : 3,
          fill: breached ? "#c03a38" : color,
        });
        const title = document.createElementNS(ns, "title");
        title.textContent =
          displayKey + " · " + p.period + " · " + fmt(p[id], col.unit);
        dot.append(title);
      }
    }
    const legend = node("span");
    const dot = node("span", undefined, "dot");
    dot.style.background = color;
    legend.append(dot, document.createTextNode(displayKey + " · " + ({RUB:"₽",ratio:"%",count:"шт."}[col.unit]||col.unit)));
    $("legend").append(legend);
    si++;
  }
  const combined = $("chart").querySelector("svg");
  if (combined) combined.append(...svg.childNodes);
  else $("chart").append(svg);
}
function extra(title, data) {
  $("extraPanel").hidden = false;
  $("extraTitle").textContent = title;
  $("extraContent").replaceChildren();
  if (Array.isArray(data) && data[0]?.source) {
    for (const d of data) {
      const block = node("div", undefined, "source");
      block.append(
        node("strong", d.title + " · " + d.revision),
        node("p", d.text),
      );
      const meta = node(
        "small",
        d.source +
          " · BM25 " +
          d.lexical.toFixed(3) +
          " · semantic " +
          d.semantic.toFixed(3) +
          " · RRF " +
          d.rrf.toFixed(3),
      );
      block.append(meta);
      $("extraContent").append(block);
    }
  } else if (data?.columns) {
    $("extraContent").append(
      table(
        data.columns.map((col) =>
          typeof col === "string" ? { id: col, title: col } : col,
        ),
        data.rows,
      ),
    );
    if (data.sql) {
      const det = node("details");
      det.append(
        node("summary", "Запрос и область данных"),
        node("pre", data.sql + "\nОбласть: " + data.scope),
      );
      $("extraContent").append(det);
    }
  } else if (data?.rows && data?.rule) renderAnomalies(data, $("extraContent"));
  else if (Array.isArray(data) && data[0]?.report) {
    for (const item of data) {
      $("extraContent").append(node("h3", item.monitor + " · " + item.rule));
      renderAnomalies(item.report, $("extraContent"));
    }
  } else if (Array.isArray(data) && data[0]?.kind === "rule") {
    const operations = {
      gt: "выше",
      gte: "не ниже",
      lt: "ниже",
      lte: "не выше",
      crosses_above: "переход выше",
      crosses_below: "переход ниже",
      consecutive_increase: "ростов подряд",
      consecutive_decrease: "снижений подряд",
      absolute_increase_gt: "абсолютный рост больше",
      relative_increase_gt: "относительный рост больше",
      absolute_decrease_gt: "абсолютное снижение больше",
      relative_decrease_gt: "относительное снижение больше",
      ci_mean: "выше верхней границы t-интервала среднего, 95%, 12 месяцев",
    };
    const rows = data.map((item) => {
      const rule = item.value.condition || item.value;
      const spec = catalog.metrics[rule.metric];
      const threshold =
        rule.threshold === null
          ? ""
          : fmt(
              rule.threshold,
              rule.op.startsWith("relative") ? "ratio" : spec?.unit,
            );
      return {
        name: item.name,
        version: item.version,
        metric: spec?.title || rule.metric,
        condition: rule.op.startsWith("consecutive")
          ? rule.steps + " " + operations[rule.op]
          : operations[rule.op] + " " + threshold,
        sample: rule.min_sample,
      };
    });
    $("extraContent").append(
      table(
        [
          { id: "name", title: "Правило" },
          { id: "version", title: "Версия" },
          { id: "metric", title: "Показатель" },
          { id: "condition", title: "Условие" },
          { id: "sample", title: "Минимальная база", unit: "count" },
        ],
        rows,
      ),
    );
  } else
    $("extraContent").append(
      node(
        "p",
        Array.isArray(data) && !data.length
          ? "Нет сохранённых правил или мониторингов."
          : "Нет результатов проверки.",
        "muted",
      ),
    );
}
function renderAnomalies(report, target) {
  if (report.reason) target.append(node("p", report.reason, "muted"));
  const unit = catalog.metrics[report.rule.metric]?.unit || "number";
  const flat = report.rows.map((r) => ({
    ...r.groups,
    date: r.date,
    status:
      {
        OK: "Норма",
        BREACHED: "Аномалия",
        INSUFFICIENT_DATA: "Недостаточно данных",
      }[r.status] || r.status,
    value: r.values.at(-1),
    mean: r.mean,
    upper: r.upper,
    sample: r.samples.at(-1),
    history: r.values.map((v) => fmt(v, unit)).join(" → "),
  }));
  const groupFields = [
    ...new Set(report.rows.flatMap((r) => Object.keys(r.groups))),
  ];
  const columns = [
    ...groupFields.map((id) => ({ id, title: label(id), unit: "category" })),
    { id: "date", title: "Месяц", unit: "date" },
    { id: "status", title: "Результат", unit: "category" },
    { id: "value", title: "Факт", unit },
    { id: "mean", title: "Историческое среднее", unit },
    { id: "upper", title: "Верхняя граница", unit },
    { id: "sample", title: "База на дату", unit: "count" },
    { id: "history", title: "История проверки", unit: "category" },
  ];
  target.append(table(columns, flat));
}
async function action(request, description) {
  const result = await api("/api/actions", {
    method: "POST",
    body: JSON.stringify({
      session_id: session.id,
      revision: session.revision,
      request,
      description,
    }),
  });
  accept(result);
  await refreshMonitors();
  return result;
}
async function refreshLegacyMonitors() {
  const monitors = await api("/api/monitors");
  monitorNames = new Set(monitors.map((item) => item.name));
  suggestMonitorName();
  $("monitors").replaceChildren();
  if (!monitors.length) {
    $("monitors").append(
      node(
        "p",
        "Мониторингов пока нет. Выберите сегмент и сохраните его.",
        "muted",
      ),
    );
    return;
  }
  for (const item of monitors) {
    const card = node("div", undefined, "monitor-card"),
      actions = node("div", undefined, "actions");
    const open = node("button", "Открыть"),
      del = node("button", "Удалить");
    open.onclick = () =>
      action(
        { kind: "monitor", action: "open", name: item.name },
        "Открыть мониторинг " + item.name,
      ).catch((e) => notify(e.message));
    del.onclick = () =>
      action(
        { kind: "monitor", action: "delete", name: item.name },
        "Удалить мониторинг " + item.name,
      ).catch((e) => notify(e.message));
    actions.append(open, del);
    card.append(
      actions,
      node("h3", item.name),
      node(
        "p",
        item.value.plan.filters
          .map((f) => label(f.field) + " " + f.op + " " + f.value)
          .join(" · ") || "Весь портфель",
        "muted",
      ),
    );
    const baseline = item.value.baseline;
    if (baseline) {
      const det = node("details");
      det.append(node("summary", "При постановке на мониторинг"));
      det.append(node("p", baseline.comment || "Причина не указана", "muted"));
      det.append(
        node(
          "p",
          "Сборка " +
            baseline.revision +
            " · данные по " +
            baseline.coverage +
            " · месяц " +
            (baseline.period || "—"),
          "muted",
        ),
      );
      const cols = [
        ...item.value.plan.groups.map((g) => ({
          id: g.field,
          title: label(g.field),
          unit: "category",
        })),
        ...Object.keys(baseline.metric_versions).map((id) => ({
          id,
          title: catalog.metrics[id]?.title || id,
          unit: catalog.metrics[id]?.unit,
        })),
      ];
      if (baseline.rows.length && cols.length)
        det.append(table(cols, baseline.rows));
      card.append(det);
    }
    const e = item.evaluation;
    if (e.analysis) {
      const at = e.analysis.rows.at(-1)?.period;
      card.append(node("span", at || "Нет наблюдений", "badge"));
      const vals = node("div", undefined, "monitor-values");
      const rows = e.analysis.rows.filter((r) => r.period === at);
      if (rows.length === 1) {
        for (const id of item.value.plan.metrics) {
          const v = node("div", undefined, "monitor-value");
          v.append(
            node("span", catalog.metrics[id].title),
            node("strong", fmt(rows[0][id], catalog.metrics[id].unit)),
          );
          vals.append(v);
        }
      } else
        vals.append(
          node(
            "span",
            rows.length + " групп · откройте мониторинг для подробностей",
            "muted",
          ),
        );
      card.append(vals);
      const comparison = item.comparison;
      if (comparison?.rows.length) {
        const detail = node("details");
        detail.append(
          node("summary", comparison.status === "CORRECTION" ? "Исправление данных" : "Что изменилось с постановки"),
          node("p", comparison.message, "muted"),
          node("p", "Данные на " + comparison.before_as_of + " → " + comparison.after_as_of, "muted"),
          table(
            [
              {id:"segment",title:"Сегмент"},
              {id:"metric_title",title:"Метрика"},
              {id:"before_period",title:"Период было",unit:"date"},
              {id:"before_display",title:"Было"},
              {id:"after_period",title:"Период стало",unit:"date"},
              {id:"after_display",title:"Стало"},
              {id:"delta_display",title:"Изменение"},
            ],
            comparison.rows.map(row => {
              const metric = catalog.metrics[row.metric];
              return {...row, metric_title:metric?.title || row.metric,
                before_display:fmt(row.before,metric?.unit),
                after_display:fmt(row.after,metric?.unit),
                delta_display:fmt(row.delta,metric?.unit === "ratio" ? "percentage_points" : metric?.unit)};
            }),
          ),
        );
        card.append(detail);
      } else if (comparison) card.append(node("p",comparison.message,"muted"));

    } else card.append(node("span", e.reason || "Ещё не пересчитан", "muted"));
    $("monitors").append(card);
  }
}
function closeMetricMenu(restoreFocus = false) {
  $("metricMenu").open = false;
  if (restoreFocus) $("metricMenu").querySelector("summary").focus();
}
$("closeMetrics").onclick = () => closeMetricMenu(true);
document.addEventListener("click", (event) => {
  if ($("metricMenu").open && !$("metricMenu").contains(event.target))
    closeMetricMenu();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && $("metricMenu").open) {
    event.preventDefault();
    closeMetricMenu(true);
  }
});
$("metrics").onchange = (event) => {
  const checked = $("metrics").querySelectorAll("input:checked");
  if (!checked.length) {
    event.target.checked = true;
    notify("Оставьте хотя бы одну метрику.");
    return;
  }
  $("metricCount").textContent = checked.length;
  calculate();
};
for (const id of [
  "periodFrom",
  "periodTo",
  "topN",
  "contribution",
  "matureOnly",
])
  $(id).onchange = calculate;
document.querySelectorAll("[data-view]").forEach(
  (b) =>
    (b.onclick = () => {
      if (!plan) return;
      const previousMetric = chartMetrics?.[0];
      rememberViewMetrics();
      viewPeriods.set(session.id + ":" + plan.view, [
        plan.period_from,
        plan.period_to,
      ]);
      plan.view = b.dataset.view;
      [plan.period_from, plan.period_to] = viewPeriods.get(
        session.id + ":" + plan.view,
      ) || [null, null];
      let savedMetrics=viewMetricChoices.get(session.id+':'+plan.view);
      if (!savedMetrics) try {savedMetrics=JSON.parse(localStorage.getItem('portfolio_metrics:'+session.id+':'+plan.view));} catch {}
      if (Array.isArray(savedMetrics) && savedMetrics.length && savedMetrics.every(id=>catalog.metrics[id])) plan.metrics=[...savedMetrics];
      else if (plan.view !== 'segments') plan.metrics=structuredClone(catalog.presets[plan.view==='calendar'?'portfolio':'overview'].metrics);
      plan.rank_metric=plan.view==='segments'?(plan.metrics.includes(previousMetric)?previousMetric:plan.metrics[0]):null;
      renderPlan();
      calculate();
    }),
);
$("chatForm").onsubmit = async (e) => {
  e.preventDefault();
  const text = $("message").value.trim();
  if (!text || busy) return;
  busy = true;
  $("send").disabled = true;
  $("send").textContent = "Анализирую…";
  $("message").value = "";
  message("user", text);
  try {
    accept(
      await api("/api/chat", {
        method: "POST",
        body: JSON.stringify({
          session_id: session.id,
          message: text,
          revision: session.revision,
        }),
      }),
    );
    await refreshMonitors();
    document.querySelectorAll("[data-operation]").forEach(b=>b.disabled=false);
    if (session.last_artifact_id) {
      const savedArtifact=await api("/api/artifacts/"+session.last_artifact_id);
      renderOperator(savedArtifact.provenance?.plan?.request?.kind||"segment",savedArtifact);
    }
  } catch (e) {
    message("assistant", e.message, true);
  } finally {
    busy = false;
    $("send").disabled = false;
    $("send").textContent = "Отправить ↗";
  }
};
$("message").onkeydown = (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    $("chatForm").requestSubmit();
  }
};
$("newSession").onclick = () => newSession().catch((e) => notify(e.message));
$("sessions").onchange = async () => {
  try {
    session = await api("/api/sessions/" + $("sessions").value);
    plan = structuredClone(session.plan);
    analysis = session.analysis;
    $("messages").replaceChildren();
    for (const m of session.history)
      message(m.role === "user" ? "user" : "assistant", m.content);
    renderPlan();
    if (analysis) renderAnalysis();
    else {
      $("analysisPanel").hidden = true;
      await calculate();
    }
    localStorage.setItem("portfolio_session", session.id);
  } catch (e) {
    notify(e.message);
  }
};
$("clearSession").onclick = async () => {
  try {
    await api("/api/sessions/" + session.id, { method: "DELETE" });
    try {
      for (const view of ["vintage", "calendar", "segments"])
        localStorage.removeItem("portfolio_chart:" + session.id + ":" + view);
    } catch {}
    await newSession();
  } catch (e) {
    notify(e.message);
  }
};
for (const id of [
  "originFrom",
  "originTo",
  "originFromMonth",
  "originToMonth",
]) {
  $(id).onchange = () => {
    if (id.endsWith("Month")) {
      const month = $(id).value;
      const input = $(id === "originFromMonth" ? "originFrom" : "originTo");
      input.value = !month
        ? ""
        : id === "originFromMonth"
          ? month + "-01"
          : new Date(
              Date.UTC(Number(month.slice(0, 4)), Number(month.slice(5, 7)), 0),
            )
              .toISOString()
              .slice(0, 10);
    }
    if (!$("originFrom").checkValidity() || !$("originTo").checkValidity())
      return;
    const from = $("originFrom").value,
      to = $("originTo").value;
    if (from && to && from > to) {
      notify("Дата начала выдач должна быть не позже даты окончания.");
      return;
    }
    const field = catalog.tables.loans.fields.origination_date.name;
    plan.filters = plan.filters.filter((f) => f.field !== field);
    if (from) plan.filters.push({ field, op: "gte", value: from });
    if (to) plan.filters.push({ field, op: "lte", value: to });
    renderPlan();
    calculate();
  };
}
$("filterForm").onsubmit = (e) => {
  e.preventDefault();
  const field = $("filterField").value;
  let conditions = [];
  if (fieldSpec(field)?.type === "TEXT") {
    const choice = $("filterCategory").value;
    if (choice === "keep") return;
    if (choice !== "") {
      const value = categoryChoices[Number(choice)];
      conditions = [
        value === null
          ? { field, op: "is_null", value: null }
          : { field, op: "eq", value },
      ];
    }
  } else {
    const mode = $("filterMode").value;
    if (mode !== "range") conditions = [{ field, op: mode, value: null }];
    else {
      const min = typed(field, $("filterMin").value),
        max = typed(field, $("filterMax").value);
      if (min !== null && max !== null && min > max) {
        notify("Минимум не может быть больше максимума.");
        return;
      }
      if (min !== null) conditions.push({ field, op: "gte", value: min });
      if (max !== null) conditions.push({ field, op: "lte", value: max });
    }
  }
  plan.filters = plan.filters
    .filter((f) => f.field !== field)
    .concat(conditions);
  renderPlan();
  calculate();
};
for (const id of ["filterMin", "filterMax"])
  $(id).onchange = () => $("filterForm").requestSubmit();
$("filterField").onchange = renderFilterEditor;
$("filterCategory").onchange = () => $("filterForm").requestSubmit();
$("filterMode").onchange = () => {
  $("filterRange").hidden = $("filterMode").value !== "range";
  $("filterMin").disabled = $("filterMax").disabled = $("filterRange").hidden;
  $("filterForm").requestSubmit();
};
$("addGroup").onclick = () => openGroup();
$("cancelGroup").onclick = () => $("groupDialog").close();
$("groupKind").onchange = syncGroupInputs;
$("groupField").onchange = () => configureGroupField($("groupField").value);
function addBand(band = null) {
  const row = node("div", undefined, "band-row");
  const isDate = fieldSpec($("groupField").value)?.type === "DATE";
  const saved = band ? [band.label, band.lower, band.upper] : ["", null, null];
  ["Название", "От (включая)", "До (не включая)"].forEach(
    (placeholder, index) => {
      const input = node(isDate && index ? "select" : "input");
      input.setAttribute("aria-label", placeholder);
      if (isDate && index) {
        const empty = node(
          "option",
          index === 1 ? "Без нижней границы" : "Без верхней границы",
        );
        empty.value = "";
        input.append(empty);
        const values = [
          ...new Set([
            ...(controls?.fields[$("groupField").value]?.values || []),
            ...(saved[index] ? [saved[index]] : []),
          ]),
        ].sort();
        for (const date of values) {
          const option = node("option", date.split("-").reverse().join("."));
          option.value = date;
          input.append(option);
        }
      } else {
        input.placeholder = index ? placeholder : "Название (необязательно)";
        if (index) {
          input.type = "number";
          input.step = "any";
        }
      }
      input.value = saved[index] ?? "";
      row.append(input);
    },
  );
  const b = node("button", "×");
  b.type = "button";
  b.onclick = () => row.remove();
  row.append(b);
  $("bandRows").append(row);
}
$("addBand").onclick = () => addBand();
$("groupForm").onsubmit = (e) => {
  e.preventDefault();
  const field = $("groupField").value,
    kind = $("groupKind").value;
  const group = { field, kind };
  if (kind === "bucket") {
    group.width = Number($("bucketWidth").value);
    group.origin = Number($("bucketOrigin").value);
  }
  if (kind === "bands")
    group.bands = [...$("bandRows").children]
      .filter((row) =>
        [...row.querySelectorAll("input, select")].some((input) =>
          input.value.trim(),
        ),
      )
      .map((row) => {
        const inputs = row.querySelectorAll("input, select");
        return {
          label: inputs[0].value,
          lower: typed(field, inputs[1].value),
          upper: typed(field, inputs[2].value),
        };
      });
  if (
    !plan.groups.some((g) => g.field === field) &&
    plan.groups.length >= controls.max_groups
  ) {
    notify(
      "Можно выбрать до " + controls.max_groups + " разрезов одновременно.",
    );
    return;
  }
  plan.groups = plan.groups.filter((g) => g.field !== field);
  plan.groups.push(group);
  $("groupDialog").close();
  renderPlan();
  calculate();
};
$("prevPage").onclick = () => {
  page--;
  renderTable();
};
$("nextPage").onclick = () => {
  page++;
  renderTable();
};
function suggestMonitorName() {
  if (!plan) return;
  const input = $("monitorName");
  if (input.value.trim() && input.value !== generatedMonitorName) return;
  const metric =
    plan.metrics.map((id) => catalog.metrics[id]?.title || id).join(", ") ||
    "Портфель";
  const groups = plan.groups.map((group) => label(group.field));
  const filters = [
    ...new Set(plan.filters.map((filter) => label(filter.field))),
  ];
  const base = [
    metric,
    groups.length ? "по " + groups.join(", ") : "",
    filters.length ? "фильтр: " + filters.join(", ") : "",
  ]
    .filter(Boolean)
    .join(" · ")
    .slice(0, 94);
  let name = base,
    suffix = 2;
  while (monitorNames.has(name)) name = base + " (" + suffix++ + ")";
  input.value = generatedMonitorName = name;
}
$("monitorName").onblur = () => {
  if (!$("monitorName").value.trim()) suggestMonitorName();
};
$("monitorForm").onsubmit = async (e) => {
  e.preventDefault();
  const name = $("monitorName").value.trim();
  if (!name) return;
  $("saveMonitor").disabled = true;
  try {
    await calculationFinished;
    await action(
      {
        kind: "monitor",
        action: "save",
        name,
        comment: $("monitorComment").value.trim(),
        chart_metrics: chartMetrics || [],
      },
      "Сохранить вид и создать мониторинг: " + name,
    );
    $("monitorName").value = "";
    $("monitorComment").value = "";
    suggestMonitorName();
  } catch (e) {
    notify(e.message);
  } finally {
    $("saveMonitor").disabled = false;
  }
};
$("recalculate").onclick = async () => {
  try {
    await api("/api/monitors/recalculate", { method: "POST" });
    await refreshMonitors();
    notify("Мониторинги пересчитаны.");
  } catch (e) {
    notify(e.message);
  }
};
$("closeExtra").onclick = () => ($("extraPanel").hidden = true);

const inspectorPanels = {
  memory: "inspectionMemory",
  llm: "inspectionLLM",
  tools: "inspectionTools",
};
function selectInspectorTab(name, focus = false) {
  for (const [key, panelId] of Object.entries(inspectorPanels)) {
    const tab = $("inspectorTab-" + key);
    const active = key === name;
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
    $(panelId).hidden = !active;
    if (active && focus) tab.focus();
  }
}
function inspectionSection(title, value, open = false) {
  const section = node("details");
  section.open = open;
  section.append(
    node("summary", title),
    node(
      "pre",
      typeof value === "string" ? value : JSON.stringify(value, null, 2),
    ),
  );
  return section;
}
function toolCalls(events) {
  // A start and its completion are one call, not two separate invocations.
  const calls = [],
    active = new Map();
  for (const event of [...events].reverse()) {
    if (event.kind === "tool") {
      if (event.status === "started") {
        const call = { ...event };
        calls.push(call);
        active.set(event.stage, call);
      } else {
        const call = active.get(event.stage);
        if (call) {
          call.status = event.status;
          call.finished_at = event.at;
          call.completion = event;
          active.delete(event.stage);
        } else calls.push({ ...event });
      }
    } else if (event.kind === "turn") {
      for (const call of active.values()) {
        call.status = event.status === "rejected" ? "rejected" : "unknown";
        call.finished_at = event.at;
      }
      active.clear();
    }
  }
  return calls.reverse();
}
function renderInspectionCalls(target, calls, modelCalls = false) {
  target.replaceChildren();
  if (!calls.length) {
    target.append(
      node(
        "p",
        modelCalls ? "Вызовов LLM пока нет." : "Вызовов инструментов пока нет.",
        "muted",
      ),
    );
    return;
  }
  target.append(
    node(
      "p",
      "В текущей выборке: " + calls.length + ". Новые сверху.",
      "muted",
    ),
  );
  const stages = {
    route: "Выбор операции",
    arguments: "Параметры операции",
    summary: "Суммаризация",
    knowledge_answer: "Ответ по методике",
    analysis: "Расчёт анализа",
    sql: "SQL-проверка",
    knowledge: "Гибридный поиск",
    monitor: "Мониторинг",
    anomaly: "Проверка аномалий",
    comparison: "Сравнение сегментов",
    reply: "Уточнение",
  };
  const statuses = {
    started: "Выполняется",
    success: "Завершён",
    rejected: "Отклонён",
    failed: "Ошибка",
    unknown: "Статус недоступен",
  };
  for (const call of calls) {
    const card = node("article", undefined, "inspection-call");
    const embedding = call.kind === "embedding";
    const heading = embedding
      ? "Эмбеддинги"
      : stages[call.stage] || call.stage || "Вызов модели";
    const state =
      call.kind === "llm_error"
        ? "Ошибка"
        : modelCalls
          ? call.finish_reason === "length"
            ? "Ответ оборван"
            : "Завершён"
          : statuses[call.status] || call.status;
    const head = node("div", undefined, "inspection-call-head");
    head.append(
      node("strong", heading),
      node(
        "span",
        state,
        call.kind === "llm_error" ||
          ["failed", "rejected"].includes(call.status)
          ? "inspection-error"
          : "muted",
      ),
    );
    const meta = node("div", undefined, "inspection-call-meta");
    if (call.at)
      meta.append(node("span", new Date(call.at).toLocaleString("ru-RU")));
    if (call.model) meta.append(node("span", call.model));
    if (call.seconds !== undefined)
      meta.append(node("span", call.seconds + " с"));
    if (modelCalls) {
      const usage = call.usage;
      if (usage?.total_tokens !== undefined)
        meta.append(
          node("span", "Токены: " + fmt(usage.total_tokens, "count")),
        );
      else meta.append(node("span", "Расход токенов недоступен"));
      if (usage?.prompt_tokens !== undefined)
        meta.append(node("span", "Вход: " + fmt(usage.prompt_tokens, "count")));
      if (usage?.completion_tokens !== undefined)
        meta.append(
          node("span", "Выход: " + fmt(usage.completion_tokens, "count")),
        );
    }
    if (call.error_type) meta.append(node("span", call.error_type));
    card.append(head, meta);
    const details = node("details");
    details.append(
      node(
        "summary",
        modelCalls
          ? "Вход, выход и метаданные"
          : "Аргументы и статус выполнения",
      ),
      node("pre", JSON.stringify(call, null, 2)),
    );
    card.append(details);
    target.append(card);
  }
}
function renderInspection(data) {
  $("inspectorRetention").textContent = data.retention_days;
  const memory = $("inspectionMemory");
  memory.replaceChildren();
  const state = data.session;
  const {
    plan,
    history,
    summary,
    sql_context,
    comparison_context,
    ...metadata
  } = state;
  for (const [title, value, open] of [
    ["Текущий анализ", plan, true],
    ["Состояние диалога", metadata],
    ["История диалога", history],
    ["Краткое резюме", summary || "Суммаризация ещё не требовалась."],
    ["Контекст SQL-проверок", sql_context],
    ["Сравнение сегментов", comparison_context],
    ["Сохранённые мониторинги", data.definitions.monitors],
    ["Сохранённые правила", data.definitions.rules],
  ])
    memory.append(inspectionSection(title, value, open));
  renderInspectionCalls(
    $("inspectionLLM"),
    data.traces.filter((event) =>
      ["llm", "llm_raw", "llm_error", "embedding"].includes(event.kind),
    ),
    true,
  );
  renderInspectionCalls($("inspectionTools"), toolCalls(data.traces));
}
for (const name of Object.keys(inspectorPanels)) {
  $("inspectorTab-" + name).onclick = () => selectInspectorTab(name);
}
$("inspectorTabs").onkeydown = (event) => {
  const names = Object.keys(inspectorPanels);
  const index = names.findIndex(
    (name) => "inspectorTab-" + name === event.target.id,
  );
  if (
    index < 0 ||
    !["ArrowRight", "ArrowLeft", "Home", "End"].includes(event.key)
  )
    return;
  event.preventDefault();
  const next =
    event.key === "Home"
      ? 0
      : event.key === "End"
        ? names.length - 1
        : (index + (event.key === "ArrowRight" ? 1 : -1) + names.length) %
          names.length;
  selectInspectorTab(names[next], true);
};
$("inspectorButton").onclick = async () => {
  try {
    const data = await api("/api/sessions/" + session.id + "/inspect");
    renderInspection(data);
    $("inspector").showModal();
  } catch (e) {
    notify(e.message);
  }
};
$("closeInspector").onclick = () => $("inspector").close();

async function init() {
  try {
    catalog = await api("/api/catalog");
    for (const id of ["filterField", "groupField"])
      $(id).replaceChildren(
        ...catalog.dimensions.map((name) => {
          const o = node("option", label(name));
          o.value = name;
          return o;
        }),
      );
    await refreshStatus();
    const saved = localStorage.getItem("portfolio_session");
    const sessions = await api("/api/sessions");
    if (saved && sessions.some((s) => s.id === saved)) {
      session = await api("/api/sessions/" + saved);
      plan = structuredClone(session.plan);
      renderPlan();
      for (const m of session.history)
        message(m.role === "user" ? "user" : "assistant", m.content);
      await refreshSessions();
      if (session.analysis) {analysis=session.analysis;renderAnalysis();} else if (status.data.coverage) await calculate();
    } else await newSession();
    await refreshMonitors();
    document.querySelectorAll("[data-operation]").forEach(b => {b.disabled=false;});
    populateContextActions();
    if (session.last_artifact_id) {
      const savedArtifact=await api("/api/artifacts/"+session.last_artifact_id);
      renderOperator(savedArtifact.provenance?.plan?.request?.kind||"segment",savedArtifact);
    }
  } catch (e) {
    notify(e.message);
  }
}
init();

const chartTooltip = node("div", undefined, "chart-tooltip");
chartTooltip.id = "chartTooltip";
chartTooltip.setAttribute("role", "tooltip");
chartTooltip.hidden = true;
document.body.append(chartTooltip);
$("chart").onpointerover = $("chart").onpointermove = (event) => {
  const point = event.target.closest("[data-chart-tooltip]");
  chartTooltip.hidden = !point;
  if (!point) return;
  chartTooltip.textContent = point.dataset.chartTooltip;
  const box = chartTooltip.getBoundingClientRect();
  chartTooltip.style.left =
    Math.max(
      8,
      Math.min(event.clientX + 12, window.innerWidth - box.width - 8),
    ) + "px";
  chartTooltip.style.top =
    Math.max(
      8,
      Math.min(event.clientY + 12, window.innerHeight - box.height - 8),
    ) + "px";
};
$("chart").onpointerleave = () => {
  chartTooltip.hidden = true;
};


// Reuses the current session, typed action endpoint, styles and result panel.
async function portfolioAction(request, toolResult = null) {
  if (!session) throw new Error("Дождитесь загрузки диалога");
  const result = await api('/api/actions', {method:'POST', body:JSON.stringify({session_id:session.id, revision:session.revision, request})});
  accept(result, toolResult);
  if (toolResult && result.kind === 'error') throw new Error(result.message);
  return result;
}
function evidenceDetails(label, value) {
  const details=node('details');details.append(node('summary',label),node('pre',JSON.stringify(value,null,2)));return details;
}
function renderOperator(kind, data, toolResult = null) {
  if (!data) return;
  if (kind==='segment'&&data.analysis_id&&data.provenance?.plan?.request?.kind)kind=data.provenance.plan.request.kind;
  const titles={sample:'Выборка кредитов',discover_segments:'Группы с повышенной просрочкой',consecutive_deterioration:'Три последовательных ухудшения',early_warning:'Ранний риск невызревших кредитов: сравнение на одинаковом MOB',partner_diagnostics:'Показатели по разрезу «Партнёр»',segment:'Сохранённый сегмент',monitor_rule:'Правило мониторинга',economic_availability:'Доступность экономики'};
  const title = titles[kind] || kind;
  const target = toolResult || $('extraContent');
  target.replaceChildren();
  if (toolResult) {
    target.hidden = false;
    target.append(node('h3', title));
  } else {
    $('extraPanel').hidden = false;
    $('extraTitle').textContent = title;
  }
  if(data.as_of) target.append(node('p','Данные на '+data.as_of,'muted'));
  if(data.rows?.some(r=>r.predicate)) target.append(node('p','Условия строк дополняют выбранные фильтры. Размер базы и сравнение показаны в таблице.','muted'));
  if (data.warnings) data.warnings.forEach(w=>target.append(node('p',w.includes('FD is observed')?'FD — наблюдаемая задержка на MOB1. Незрелый NPL@4MOB не заменяется прогнозом.':w.includes('Association')?'Сегменты могут пересекаться; их вклад нельзя просто складывать. Связь не доказывает причину.':w.includes('Monotonic')?'Последовательное изменение описывает наблюдения, но само по себе не доказывает причину.':w.includes('Impact is excess')?'Вклад показывает превышение суммы просрочки, а не прогноз будущих потерь.':w,'muted')));
  if (data.forecast_status) target.append(node('p','Прогноз NPL@4MOB: '+(data.forecast_status==='unavailable'?'недоступен — валидированная модель не подключена':data.forecast_status))); 
  if (kind==='sample') target.append(node('p','Показано '+data.returned_count+' из '+data.eligible_count+' подходящих договоров.'));
  if (kind === 'monitor_rule' && data.metric) {
    const metric = catalog.metrics[data.metric]?.selection_label || data.metric;
    target.append(node('p', 'Метрика: ' + metric));
    if (data.rule_type === 'threshold') {
      target.append(node('p', 'Условие: значение выше ' + fmt(data.threshold, 'ratio')));
    } else if (data.rule_type === 'consecutive_deterioration') {
      target.append(node('p', 'Условие: три ухудшения подряд по четырём месячным точкам.'));
    }
    if (data.min_n != null) target.append(node('p', 'Минимум наблюдений: ' + data.min_n));
  }
  const rows=data.rows||(data.evidence?[{metric:data.metric,observed_value:data.evidence.value,sample_n:data.evidence.sample,availability:data.status}]:[]);
  if (kind === 'segment' && !rows.length && Array.isArray(data.rows)) {
    target.querySelector('h3')?.replaceChildren('Сохранённые сегменты');
    target.append(node('p', 'Сохранённых сегментов пока нет. Сегмент можно сохранить из результатов поиска.'));
    return;
  }
  if (!rows.length && !['DRAFT','ACTIVE'].includes(data.status) && !data.id) target.append(node('p',data.status==='UNAVAILABLE'?'Недоступно: '+(data.missing_inputs||[]).join(', '):'Нет подходящих наблюдений. Проверьте период, зрелость и размер выборки.'));
  else {
    const columns = {
      discover_segments:[['segment_label','Условия группы'],['metric_value','Риск','ratio'],['benchmark','Сопоставимая база','ratio'],['delta','Отклонение','percentage_points'],['sample_n','Кредитов','count'],['comparison_n','В сравнении','count'],['excess_bad_exposure','Избыточная плохая экспозиция','RUB']],
      consecutive_deterioration:[['segment_label','Условия группы'],['months','Месяцы'],['measurements','Четыре значения'],['transitions','Три изменения'],['samples','n по месяцам'],['trend','Ухудшение подряд']],
      early_warning:[['cohort','Винтаж'],['segment_label','Условия группы'],['current_mob','MOB','count'],['observed','Ранняя просрочка','ratio'],['reference_value','История на том же MOB','ratio'],['delta','Отклонение','percentage_points'],['sample_n','Кредитов','count'],['mature_metric','NPL30@4MOB']],
      partner_diagnostics:[['partner_id','Партнёр'],['applications','Заявки','count'],['approval_rate','Одобрение','ratio'],['loans','Зрелые выдачи','count'],['risk_value','Зрелый риск','ratio'],['volume_delta','Δ выдач','count'],['risk_delta','Δ риска','percentage_points'],['economy','Экономика']],
      segment:rows.every(row => row.expression)?[['id','Название'],['segment_label','Условия'],['version','Версия']]:null,
      economic_availability:[['metric','Метрика'],['availability','Доступность'],['dependencies','Необходимые данные']],
      monitor_rule:data.evidence?[['metric','Метрика'],['observed_value','Значение','ratio'],['sample_n','Наблюдений','count'],['availability','Состояние']]:[['name','Название'],['metric','Метрика'],['rule_type','Условие'],['availability','Статус']]
    }[kind] || Object.keys(rows[0]).filter(k=>!['predicate','points','uncertainty','value'].includes(k)).map(k=>[k,label(k)]);
    const groupLabel=r=>{const filters=r.predicate||r.expression;return filters?.length?filters.map(f=>label(f.field)+' '+({eq:'=',ne:'≠',gte:'≥',gt:'>',lte:'≤',lt:'<',in:'в списке',not_in:'вне списка',is_null:'не заполнено',not_null:'заполнено'}[f.op]||f.op)+' '+(Array.isArray(f.value)?f.value.join(', '):f.value??'')).join(' · '):'Текущий отбор';};
    const display=rows.map(r=>({...r, segment_label:groupLabel(r),
      months:r.dates?.map(d=>d.slice(0,7)).join(' → '),
      measurements:r.values?.map(v=>fmt(v,'ratio')).join(' → '),
      transitions:r.deltas?.map(v=>fmt(v,'percentage_points')).join(' / '),
      samples:r.n_by_period?.join(' / '),trend:r.is_consecutive_deterioration?'Да':'Не подтверждено',
      observed:r.early_metric?.value,reference_value:r.reference?.value,
      mature_metric:r.npl30_4mob?.status==='IMMATURE_COHORT'?'Не созрел':'—',
      risk_value:r.risk?.value,economy:r.economic_status==='UNAVAILABLE'?'Недоступна':'—',
      availability:r.availability||r.evaluation?.status||(r.status==='UNAVAILABLE'?'Недоступно':r.active?'Активен':r.status==='DRAFT'?'Черновик':r.status),
      dependencies:r.missing_inputs?.join(', ')
    }));
    const wrap=node('div',undefined,'table-scroll');
    let sorted=[...display], direction=1;
    const redraw=()=>{
      const t=table(columns.map(([id,title,unit])=>({id,title,unit})),sorted);
      [...t.querySelectorAll('th')].forEach((th,index)=>{
        const sort=node('button',columns[index][1], 'quiet');
        sort.onclick=()=>{const key=columns[index][0];sorted.sort((a,b)=>direction*(typeof a[key]==='number'&&typeof b[key]==='number'?a[key]-b[key]:String(a[key]??'').localeCompare(String(b[key]??''),'ru')));direction*=-1;redraw();};
        th.replaceChildren(sort);
      });
      wrap.replaceChildren(t);
    };redraw();target.append(wrap);
    rows.forEach((row,index)=>{
      const block=node('div',undefined,'mvp-row-actions');
      block.append(node('strong',row.predicate||row.expression?groupLabel(row):row.partner_id||label(row.metric)||('Строка '+(index+1))));
      if (row.source_analysis_id&&row.expression) {
        const openSaved=node('button','Открыть сохранённый сегмент');
        openSaved.onclick=()=>portfolioAction({kind:'segment',action:'open_saved',name:row.id,version:row.version}, toolResult).catch(e=>notify(e.message));block.append(openSaved);
      }
      if (data.analysis_id&&row.predicate) {
        for (const [label,action] of [['Открыть винтажи','drill_down'],['Сохранить сегмент','save']]) {
          const b=node('button',label);b.onclick=async()=>{
            const name=action==='save'?prompt('Имя сегмента'):'';
            if (action==='save'&&!name) return;
            try {await portfolioAction({kind:'segment',action,analysis_id:data.analysis_id,row:index,name:name||''}, toolResult);} catch(e){notify(e.message);}
          };block.append(b);
        }
        const monitor=node('button','Черновик мониторинга');monitor.onclick=async()=>{
          try {await portfolioAction({kind:'monitor_rule',action:'draft',name:('Наблюдение: '+groupLabel(row)).slice(0,100),metric:data.metric,predicate:row.predicate,rule_type:kind==='consecutive_deterioration'?'consecutive_deterioration':'threshold'}, toolResult);}catch(e){notify(e.message);}
        };block.append(monitor);
      }
      if(block.querySelector('button'))target.append(block);
    });
  }
  if (data.portfolio_points) {
    const details=node('details');details.append(node('summary','Портфель на том же MOB'));
    details.append(table([{id:'date',title:'Месяц выдачи'},{id:'value',title:'Значение',unit:'ratio'},{id:'sample',title:'n',unit:'count'}],data.portfolio_points));target.append(details);
  }
  if (data.change_attribution) {
    const a=data.change_attribution, details=node('details');
    details.append(node('summary','Изменение портфеля · вклад без двойного счёта'));
    if(a.status==='AVAILABLE') {
      details.append(node('p',a.periods.join(' → ')+' · тот же MOB '+a.comparison_mob+' · изменение '+fmt(a.total_change,'percentage_points')));
      details.append(node('p','Строки — непересекающиеся группы принадлежности к выбранным сегментам. Разложение описывает состав и изменение внутри групп; причинность не установлена.','muted'));
      const wrap=node('div',undefined,'table-scroll');
      wrap.append(table([{id:'segments',title:'Группа'},{id:'n_start',title:'n в начале',unit:'count'},{id:'n_end',title:'n в конце',unit:'count'},
                         {id:'mix',title:'Изменение состава',unit:'percentage_points'},{id:'within',title:'Внутри групп',unit:'percentage_points'},
                         {id:'contribution',title:'Суммарный вклад',unit:'percentage_points'}],a.components.map(c=>({...c,segments:c.segments.join(', ')||'Остальные'}))));
      details.append(wrap);
    } else details.append(node('p','Недостаточно сопоставимых групп: '+(a.missing_inputs||[]).join(', ')));
    details.append(evidenceDetails('Метод и сверка',a));target.append(details);
  }
  const draft=data.monitor_draft||(data.status==='DRAFT'?data:null);
  if (draft) {
    target.append(evidenceDetails('Проверить черновик правила',draft));
    const activate=node('button','Активировать проверенное правило');activate.onclick=()=>portfolioAction({kind:'monitor_rule',action:'activate',monitor_id:draft.monitor_id}, toolResult).catch(e=>notify(e.message));target.append(activate);
  }
  target.append(evidenceDetails('Технические детали расчёта',data.provenance||data));
  if (data.excluded_candidates) target.append(evidenceDetails('Исключения и область поиска',{excluded:data.excluded_candidates,search_space:data.search_space,source_exclusions:data.source_exclusions,multiple_testing_policy:data.multiple_testing_policy}));
}
async function loadPortfolioAlerts() {
  const data=await api('/api/alerts');const target=$('alertCards');target.replaceChildren();
  $('alertPanel').hidden=!data.alerts.length;
  for (const alert of data.alerts) {
    const card=node('div',undefined,'source');card.dataset.alertId=alert.id;
    card.append(node('strong',alert.type==='breached'?'Порог нарушен':'Восстановление'),node('p',(alert.name||'Мониторинг')+' · '+(alert.evaluation.as_of||'Дата проверки не указана')+' · '+fmt(alert.evaluation.value,'ratio')));
    const open=node('button','Открыть точный анализ');open.onclick=async()=>{
      try {renderOperator('monitor_rule',await api('/api/artifacts/'+alert.evaluation.analysis_id));}catch(e){notify(e.message);}
    };card.append(open);target.append(card);
  }
}
function populateRiskActions() {
  if (!catalog || !plan) return;
  const pointRatio = id => catalog.metrics[id]?.family === 'point' && catalog.metrics[id]?.op === 'ratio';
  const available = Object.keys(catalog.metrics).filter(pointRatio);
  const defaultMetric = 'npl30_4mob';
  const selectMetrics = (select, ids, fallback, emptyText) => {
    const previous = select.value;
    select.replaceChildren(...ids.map(id => new Option(catalog.metrics[id].selection_label || catalog.metrics[id].title, id)));
    if (!ids.length) select.add(new Option(emptyText, ''));
    const selection = ids.includes(previous) ? previous : fallback || ids[0];
    if (selection) select.value = selection;
  };
  selectMetrics($('discoveryMetric'), available, available.includes(defaultMetric) ? defaultMetric : null, 'Нет доступных метрик просрочки');
  selectMetrics($('trendMetric'), plan.metrics.filter(pointRatio), null, 'Выберите выше NPL-метрику на MOB');
  for (const [button, metric] of [['runDiscovery', 'discoveryMetric'], ['runTrend', 'trendMetric']]) {
    $(button).disabled = $(button).dataset.running === 'true' || !$(metric).value || !status?.data.coverage;
  }
}
function populateContextActions() {
  const early=$('earlyMetric'), features=$('discoveryFeatures');
  if(!catalog||!early||!features)return;
  const priorEarly=early.value, priorFeatures=[...features.selectedOptions].map(o=>o.value), populated=features.dataset.populated==='true';
  early.replaceChildren();features.replaceChildren();
  for(const [id,spec] of Object.entries(catalog.metrics)) {
    if(spec.family==='point'&&spec.op==='ratio'&&spec.horizon>=1&&spec.horizon<=3)early.add(new Option(spec.title+' · MOB'+spec.horizon,id));
  }
  if([...early.options].some(o=>o.value===priorEarly))early.value=priorEarly;else if([...early.options].some(o=>o.value==='first_payment_delay'))early.value='first_payment_delay';
  for(const field of catalog.dimensions) {
    const entry=Object.entries(catalog.tables.loans.fields).find(([,spec])=>spec.name===field);
    if(!entry)continue;
    const [role,spec]=entry;
    if(spec.present===false||!(spec.discovery_enabled??['channel','score','product','new_repeat','region','partner_id'].includes(role)))continue;
    const option=new Option(spec.title||field,field);option.selected=populated?priorFeatures.includes(field):['channel','score'].includes(role);features.add(option);
  }
  features.dataset.populated='true';
  populateRiskActions();
}
function metricsForView(view) {
  return Object.entries(catalog.metrics).filter(([, metric]) =>
    view === "segments" || (metric.family === "stock") === (view === "calendar")
  );
}
function populateResearchTools() {
  const fields = catalog.dimensions.filter(field => fieldSpec(field)?.present !== false);
  const metrics = metricsForView(plan.view);
  for (const id of ["attributesMetric", "pairsMetric"]) {
    const select = $(id), previous = select.value;
    select.replaceChildren(...metrics.map(([key, metric]) => new Option(metric.selection_label || metric.title, key)));
    const available = new Set(metrics.map(([key]) => key));
    select.value = available.has(previous) ? previous : plan.metrics.find(key => available.has(key)) || metrics[0]?.[0] || "";
  }
  for (const [index, id] of ["pairFirst", "pairSecond"].entries()) {
    const select = $(id), previous = select.value;
    select.replaceChildren(...fields.map(field => new Option(label(field), field)));
    select.value = fields.includes(previous) ? previous : fields[index] || "";
  }
  const fieldset = $("attributesFields");
  if (fieldset.dataset.fields === JSON.stringify(fields)) return;
  const previous = new Set([...fieldset.querySelectorAll("input:checked")].map(input => input.value));
  if (!fieldset.dataset.fields) for (const field of fields.slice(0, 2)) previous.add(field);
  fieldset.dataset.fields = JSON.stringify(fields);
  fieldset.querySelectorAll("label").forEach(element => element.remove());
  for (const field of fields) {
    const option = node("label"), checkbox = node("input");
    checkbox.type = "checkbox";
    checkbox.value = field;
    checkbox.checked = previous.has(field);
    option.append(checkbox, label(field));
    fieldset.append(option);
  }
}
function researchGroup(basePlan, field) {
  const current = basePlan.groups.find(group => group.field === field);
  if (current) return current;
  const defaults = catalog.default_buckets[field];
  return defaults ? {field, kind: "bucket", ...defaults} : {field, kind: "category"};
}
function researchContext() {
  return JSON.stringify({session: session.id, plan, snapshot: analysis?.snapshot_id});
}
function researchTable(data, metricId, fields, context) {
  const fragment = document.createDocumentFragment();
  if (data.plan.view === "calendar" && data.rows.length) {
    fragment.append(node("p", "Отчётный месяц: " + monthLabel(data.rows[0].period), "muted"));
  }
  if (!data.rows.length) {
    fragment.append(node("p", "Нет подходящих групп в текущем отборе."));
    return fragment;
  }
  const metric = data.columns.find(column => column.id === metricId);
  const columns = [
    ...data.columns.filter(column => fields.includes(column.id)),
    {...metric, title: metricColumnTitle(metric)},
    {id: "base_count", title: "Размер базы, шт.", unit: "count"},
    {id: "action", title: "Отбор"},
  ];
  const statuses = {
    PRELIMINARY: "Ещё не вызрело",
    MISSING_OBSERVATION: "Не хватает срезов",
    NO_OBSERVATIONS: "Нет наблюдений",
    ZERO_DENOMINATOR: "Нулевая база для доли",
  };
  const rows = data.rows.map(row => ({
    ...row,
    base_count: row._evidence[metricId].sample,
    metric_status: statuses[row._evidence[metricId].status] || "",
  }));
  if (rows.some(row => row.metric_status)) {
    columns.splice(-1, 0, {id: "metric_status", title: "Состояние"});
  }
  const wrap = node("div", undefined, "table-scroll");
  const resultTable = table(columns, rows);
  resultTable.querySelectorAll("tbody tr").forEach((tr, index) => {
    const button = node("button", "Применить условия");
    button.type = "button";
    button.onclick = async () => {
      const result = button.closest(".tool-results");
      await calculationFinished;
      if (!result?.contains(button)) return;
      if (researchContext() !== context) {
        notify("Отбор изменился. Рассчитайте таблицу ещё раз.");
        return;
      }
      const filters = [...plan.filters];
      for (const condition of rows[index]._conditions) {
        if (!filters.some(filter => JSON.stringify(filter) === JSON.stringify(condition))) filters.push(condition);
      }
      if (filters.length > 30) {
        notify("Достигнут предел в 30 условий. Уберите лишние условия отбора.");
        return;
      }
      plan.filters = filters;
      renderPlan();
      await calculate();
      if (result.contains(button) && JSON.stringify(plan.filters) === JSON.stringify(filters)) {
        result.replaceChildren(node("p", "Условия применены. Результаты обновлены в основном анализе."));
      }
    };
    tr.lastElementChild.replaceChildren(button);
  });
  wrap.append(resultTable);
  fragment.append(wrap);
  if (rows.some(row => row._evidence[metricId].status === "PRELIMINARY")) {
    fragment.append(node("p", "* Предварительное значение. Часть кредитов ещё не достигла нужного MOB.", "muted"));
  }
  return fragment;
}
async function runResearchTool(form, metric, groupSets) {
  const result = form.nextElementSibling;
  const button = form.querySelector("button[type=submit]");
  result.hidden = false;
  if (!groupSets.length || groupSets.length > 4 || groupSets.some(fields => fields.some(field => !field) || new Set(fields).size !== fields.length)) {
    result.replaceChildren(node("p", "Выберите разные признаки в пределах указанного количества."));
    return;
  }
  button.disabled = true;
  result.replaceChildren(node("p", "Выполняется расчёт…", "muted"));
  try {
    await calculationFinished;
    const context = researchContext();
    const basePlan = structuredClone(plan);
    const snapshot = basePlan.snapshot_id || analysis?.snapshot_id;
    if (!snapshot) throw new Error("Сначала рассчитайте анализ на опубликованных данных.");
    const results = [];
    for (const fields of groupSets) {
      const response = await api("/api/analysis-tools/run", {
        method: "POST",
        body: JSON.stringify({
          plan: {...basePlan, snapshot_id: snapshot, metrics: [metric], statistics: [],
                 groups: fields.map(field => researchGroup(basePlan, field)), rank_metric: null},
          operation: {kind: "group_table"},
        }),
      });
      results.push(node("h3", fields.map(label).join(" × ")), researchTable(response.data, metric, fields, context));
    }
    if (researchContext() !== context) throw new Error("Отбор изменился. Рассчитайте таблицу ещё раз.");
    result.replaceChildren(...results);
  } catch (error) {
    result.replaceChildren(node("p", error.message));
  } finally {
    button.disabled = false;
  }
}
$("attributesForm").onsubmit = event => {
  event.preventDefault();
  const groups = [...$("attributesFields").querySelectorAll("input:checked")].map(input => [input.value]);
  runResearchTool(event.currentTarget, $("attributesMetric").value, groups);
};
$("pairsForm").onsubmit = event => {
  event.preventDefault();
  runResearchTool(event.currentTarget, $("pairsMetric").value, [[$("pairFirst").value, $("pairSecond").value]]);
};

const toolTabs = [...document.querySelectorAll('.analysis-tool-tabs [role="tab"]')];
function selectToolTab(active) {
  for (const tab of toolTabs) {
    const selected = tab === active;
    tab.setAttribute('aria-selected', String(selected));
    tab.tabIndex = selected ? 0 : -1;
    $(tab.getAttribute('aria-controls')).hidden = !selected;
  }
}
toolTabs.forEach((tab, index) => {
  tab.onclick = () => selectToolTab(tab);
  tab.onkeydown = event => {
    const key = event.key;
    const next = key === 'Home' ? 0 : key === 'End' ? toolTabs.length - 1 :
      key === 'ArrowRight' ? (index + 1) % toolTabs.length :
      key === 'ArrowLeft' ? (index + toolTabs.length - 1) % toolTabs.length : null;
    if (next === null) return;
    event.preventDefault();
    selectToolTab(toolTabs[next]);
    toolTabs[next].focus();
  };
});
let toolActionFinished = Promise.resolve();
function contextAction(button, request) {
  const result = button.closest('[role="tabpanel"]').querySelector('.tool-results');
  button.dataset.running = 'true';
  button.disabled = true;
  result.hidden = false;
  result.replaceChildren(node('p', 'Выполняется расчёт…', 'muted'));
  const sessionId = session?.id;
  toolActionFinished = toolActionFinished.then(async () => {
    try {
      await calculationFinished;
      if (session?.id !== sessionId) {
        result.hidden = true;
        return;
      }
      await portfolioAction(request, result);
    } catch (error) {
      result.replaceChildren(node('p', error.message));
    } finally {
      delete button.dataset.running;
      button.disabled = false;
      populateRiskActions();
    }
  });
}

$('runEarly').onclick=()=>{const metric=$('earlyMetric').value;if(metric)contextAction($('runEarly'),{kind:'early_warning',metric,current_mob:catalog.metrics[metric].horizon,group_scope:'current_context',min_n:Number($('earlyMin').value)});};
$('runTrend').onclick=()=>contextAction($('runTrend'),{kind:'consecutive_deterioration',metric:$('trendMetric').value,group_scope:'current_context',min_n:Number($('trendMin').value)});
$('runDiscovery').onclick=()=>contextAction($('runDiscovery'),{kind:'discover_segments',metric:$('discoveryMetric').value,features:[...$('discoveryFeatures').selectedOptions].map(o=>o.value),score_edges:$('discoveryEdges').value.split(',').map(v=>Number(v.trim())),min_n:Number($('discoveryMin').value)});
document.querySelector('[data-operation="sample"]').onclick = event => contextAction(event.currentTarget, {kind:'sample', source:'loans'});
loadPortfolioAlerts().catch(()=>{});

$("refreshSnapshot").onclick=()=>portfolioAction({kind:"analysis",actions:[]}).catch(e=>notify(e.message));

$('showSavedSegments').onclick = event => contextAction(event.currentTarget, {kind:'segment', action:'list'});

async function refreshMonitors() {
  await refreshLegacyMonitors();
  const pinned=await api('/api/pinned-monitors');
  const area=$('monitorRules');
  area.replaceChildren();
  if (!pinned.length) {
    area.append(node('p', 'Правил пока нет. Черновик можно создать из результата поиска групп.', 'muted'));
    return;
  }
  for (const monitor of pinned) {
    const card=node('div',undefined,'source');
    card.append(node('strong',monitor.name),node('p',(monitor.active?'Активен':'Черновик')+' · '+monitor.metric+'@'+monitor.metric_version+' · минимум '+monitor.min_n+' наблюдений'+(monitor.evaluation?' · '+monitor.evaluation.status:'')));
    const open=node('button','Открыть правило и проверку');
    const details = node('div', undefined, 'tool-results');
    details.hidden = true;
    open.onclick = () => {
      const view = current ? {...monitor, evidence:{value:current.value, sample:current.n}, as_of:current.as_of, status:current.status} : monitor;
      renderOperator('monitor_rule', view, details);
    };
    const current=monitor.evaluation, previous=monitor.previous_evaluation;
    if (current) {
      card.append(node("p","Текущая проверка: "+(current.as_of||"дата не указана")+" · "+fmt(current.value,catalog.metrics[monitor.metric]?.unit)));
      if (previous && previous.snapshot_id!==current.snapshot_id && (previous.as_of!==current.as_of || previous.value!==current.value)) {
        card.append(node("p",(previous.as_of===current.as_of?"До исправления: ":"Предыдущая проверка: ")+(previous.as_of||"дата не указана")+" · "+fmt(previous.value,catalog.metrics[monitor.metric]?.unit),"muted"));
      } else card.append(node("p",previous?"Новых сопоставимых значений нет.":"Первая проверка; предыдущих данных для сравнения нет.","muted"));
    }
    card.append(open, details);area.append(card);
  }
}
