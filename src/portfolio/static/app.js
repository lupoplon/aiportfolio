import {applyMetricPresentation, metricGroups, setMetricOptions} from "./metric-presentation.js?v=npl-groups";

const viewMetricChoices = new Map();
const applicationReturnPlans = new Map();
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
  return applyMetricPresentation(data);
}
function fieldSpec(name) {
  return Object.values(catalog.tables.loans.fields).find(f => f.name === name)
    || Object.values(catalog.tables.applications.fields).find(f => f.name === name);
}
function label(name) {
  if (name === decisionField()) return "Решение по заявке";
  const field = fieldSpec(name);
  const title = field?.title || name;
  if (!field?.source_field) return title;
  const normalize = (value) => value.toLowerCase().replaceAll("ё", "е");
  const duplicate = catalog.dimensions.some((other) => {
    const spec = fieldSpec(other);
    return other !== name && normalize(spec?.title || other) === normalize(title);
  });
  const source = {features: "из файла признаков", loans: "из файла выдач", bki: "из БКИ"}[field.source];
  return duplicate ? title + " (" + (source || "из выгрузки") + ")" : title;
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
        const preset = numericField(field) && numericBuckets(field, 10);
        if (numericField(field) && !preset) {
          openGroup(field);
          return;
        }
        plan.groups.push(preset ? {field, kind: "bucket", ...preset} : {field, kind: "category"});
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
  const dimensions = catalog.dimensions.filter((field) => {
    const sourceField = fieldSpec(field)?.source_field;
    const duplicateRole = sourceField && sourceField !== field
      && catalog.dimensions.includes(sourceField)
      && !fieldSpec(sourceField)?.source_field;
    return !duplicateRole || plan.groups.some((group) => group.field === field);
  });
  $("groupChoices").replaceChildren(...dimensions.map(makeChoice));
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
function numericBuckets(field, count) {
  const {minimum, maximum, type} = controls?.fields[field] || {};
  if (!Number.isFinite(minimum) || !Number.isFinite(maximum)) return null;
  const span = maximum - minimum;
  const raw = span ? span / count : Math.abs(minimum) / count || 1;
  const quantum = Math.max(10 ** (Math.floor(Math.log10(raw)) - 1),
    type === "INTEGER" ? 1 : type === "MONEY" ? 0.01 : Number.MIN_VALUE);
  const width = Number(((Math.floor(raw / quantum + 1e-10) + 1) * quantum).toPrecision(12));
  return Number.isFinite(width) && width > 0 ? {width, origin: minimum} : null;
}
function applyBucketPreset(field, count) {
  const preset = count && numericBuckets(field, Number(count));
  if (!preset) return;
  $("bucketWidth").value = preset.width;
  $("bucketOrigin").value = preset.origin;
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
  const preset = numericField(field) && numericBuckets(field, 10);
  for (const option of $("bucketPreset").options) option.disabled = !!option.value && !preset;
  $("bucketPreset").value = preset && existing?.kind !== "bucket" ? "10" : "";
  $("bucketWidth").value = existing?.width ?? preset?.width ?? defaults?.width ?? "";
  $("bucketOrigin").value = existing?.origin ?? preset?.origin ?? defaults?.origin ?? 0;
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
function categoryValue(field, value) {
  const labels = catalog && fieldSpec(field)?.value_labels;
  return labels && Object.hasOwn(labels, value) ? labels[value] : value;
}
function filterSummary(condition) {
  const decision = condition.field === decisionField();
  const field = decision ? "Решение по заявке" : label(condition.field);
  const operator = {
    eq: "=", ne: "≠", gte: "≥", gt: ">", lte: "≤", lt: "<",
    in: "в списке", not_in: "вне списка",
    is_null: "не заполнено", not_null: "заполнено", outside_bands: "вне заданных интервалов",
  }[condition.op] || condition.op;
  const show = (value) => decision ? catalog.decision[String(value)] || value : categoryValue(condition.field, value);
  const value = Array.isArray(condition.value) ? condition.value.map(show).join(", ") : show(condition.value);
  return field + " " + operator + (value != null && condition.op !== "outside_bands" ? " " + value : "");
}
function decisionField() {
  return catalog.tables.applications.fields.decision.name;
}
function isApplicationPlan() {
  return plan.metrics.length > 0 && plan.metrics.every(id => catalog.metrics[id]?.family === "application");
}
function currentChartKey() {
  const view = isApplicationPlan() && applicationReturnPlans.has(session.id) ? "applications" : plan.view;
  return "portfolio_chart:" + session.id + ":" + view;
}
function renderApplicationScope() {
  const scope = $("applicationScope");
  if (!plan) return;
  scope.hidden = !isApplicationPlan();
  if (scope.hidden) applicationReturnPlans.delete(session.id);
  const toggle = $("applicationView");
  toggle.textContent = scope.hidden ? "Анализ заявок" : "Закрыть анализ заявок";
  toggle.setAttribute("aria-expanded", String(!scope.hidden));
  const output = $("applicationRows");
  const context = researchContext();
  if (output.dataset.context !== context) {
    output.hidden = true;
    output.replaceChildren();
    output.dataset.context = context;
  }
  if (scope.hidden) return;
  const field = decisionField();
  const filter = plan.filters.find(item => item.field === field);
  const choices = [0, 1, 2].map(value => new Option(catalog.decision[String(value)] || String(value), String(value)));
  const select = $("applicationDecision");
  select.replaceChildren(new Option("Все решения", ""), ...choices);
  if (filter?.op === "eq") select.value = String(filter.value);
  else if (filter) {
    select.add(new Option("Текущие условия", "keep"));
    select.value = "keep";
  }
  $("groupByDecision").checked = plan.groups.some(group => group.field === field);
}
$("applicationView").onclick = () => {
  if (!plan) return;
  if (isApplicationPlan()) {
    const field = decisionField();
    plan = applicationReturnPlans.get(session.id) || {
      ...plan, ...catalog.presets.overview,
      filters: plan.filters.filter(filter => filter.field !== field),
      groups: plan.groups.filter(group => group.field !== field),
      statistics: [], rank_metric: null,
    };
    renderPlan();
    submitAnalysis(structuredClone(plan));
    return;
  }
  applicationReturnPlans.set(session.id, structuredClone(plan));
  plan = {...plan, view: "vintage", metrics: ["application_count", "approval_rate"],
          statistics: [], rank_metric: null, mature_only: false};
  renderPlan();
  calculate();
};
$("applicationDecision").onchange = () => {
  const value = $("applicationDecision").value;
  if (value === "keep") return;
  const field = decisionField();
  plan.filters = plan.filters.filter(item => item.field !== field);
  if (value !== "") plan.filters.push({field, op: "eq", value: Number(value)});
  renderPlan();
  calculate();
};
$("groupByDecision").onchange = () => {
  const checkbox = $("groupByDecision");
  const field = decisionField();
  if (checkbox.checked && plan.groups.length >= (controls?.max_groups || 4)) {
    checkbox.checked = false;
    notify("Уберите один из действующих разрезов.");
    return;
  }
  plan.groups = plan.groups.filter(group => group.field !== field);
  if (checkbox.checked) plan.groups.push({field, kind: "category"});
  renderPlan();
  calculate();
};

$("showApplicationSample").onclick = async () => {
  const button = $("showApplicationSample"), output = $("applicationRows");
  button.disabled = true;
  output.hidden = false;
  output.replaceChildren(node("p", "Загружаем заявки…"));
  try {
    await calculationFinished;
    if (output.hidden || !isApplicationPlan()) return;
    const context = researchContext();
    const fields = catalog.tables.applications.fields;
    const response = await api("/api/analysis-tools/run", {
      method: "POST",
      body: JSON.stringify({
        plan: {...plan, snapshot_id: plan.snapshot_id || analysis?.snapshot_id},
        operation: {kind: "sample", source: "applications", columns: [
          fields.application_id.name, decisionField(), fields.application_date.name,
          catalog.tables.loans.fields.score.name, catalog.tables.loans.fields.channel.name,
        ]},
      }),
    });
    if (context !== researchContext()) throw new Error("Отбор изменился. Откройте заявки ещё раз.");
    renderOperator("sample", response.data, output);
  } catch (error) {
    output.replaceChildren(node("p", error.message));
  } finally {
    button.disabled = false;
  }
};

function renderPlan() {
  renderApplicationScope();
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
    for (const group of metricGroups(availableMetrics)) {
      const container = group.title ? node("fieldset", undefined, "metric-family") : $("metrics");
      if (group.title) container.append(node("legend", group.title));
      for (const [id, metric] of group.entries) {
        const label = node("label");
        const checkbox = node("input");
        checkbox.type = "checkbox";
        checkbox.value = id;
        label.append(checkbox, node("span", metric.title));
        container.append(label);
      }
      if (group.title) $("metrics").append(container);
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
  if (!session || !plan || (applicationReturnPlans.has(session.id) && isApplicationPlan())) return;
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
    chartMetricsKey = currentChartKey();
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
function calculate() {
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
  return submitAnalysis(desired);
}

async function submitAnalysis(desired) {
  if (!session || !status.data.coverage) return;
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
    analysis ? "Открыт обзор портфеля. Можно уточнить разрез, период или метрики." : "Портфель пока не загружен. Откройте «Загрузка данных» и выберите три исходных файла.",
  );
  renderPlan();
  if (analysis) renderAnalysis();
  else $("analysisPanel").hidden = true;
  await refreshSessions();
  localStorage.setItem("portfolio_session", session.id);
}
function renderResultMeta() {
  const latest = status?.data;
  const available = !!analysis && latest?.revision > analysis.revision && latest.snapshot_id !== analysis.snapshot_id;
  $("refreshSnapshot").hidden = !available;
  $("resultMeta").textContent = analysis ? "Расчёт по данным на " + analysis.coverage +
    (available ? " · Новые данные на " + latest.coverage : "") : "";
}
function renderAnalysis() {
  $("analysisPanel").hidden = false;
  $("emptyState").hidden = true;
  renderResultMeta();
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
  const applicationPeriod = analysis.application_period;
  if (applicationPeriod) {
    const dates = monthLabel(applicationPeriod.from) + " — " + monthLabel(applicationPeriod.to);
    $("scope").append(" · " + (plan.view === "segments" ? "Итог за " : "Окно заявок ") + dates);
  }
  const metrics = analysis.columns.filter(
    (c) => !["date", "category"].includes(c.unit),
  );
  $("warnings").replaceChildren(
    ...(applicationPeriod?.missing_months.length ? [node("p", "В отборе нет заявок за " + applicationPeriod.missing_months.map(monthLabel).join(", "))] : []),
    ...(analysis.warnings || []).map((w) => node("p",
      w === "CLEANED_POPULATION_PARTIAL"
        ? "Расчёт по очищенной базе: часть основных данных исключена или неизвестна. Улучшение риска не подтверждено."
        : w)),
  );
  const savedChartKey = currentChartKey();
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
  refreshOpenResearch();
}
function segmentKey(row) {
  return JSON.stringify(plan.groups.map((group) => row[group.field] ?? null));
}
function segmentLabel(row) {
  return (
    plan.groups.map((group) => fmt(categoryValue(group.field, row[group.field]), "category")).join(" × ") ||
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
          periodCell ? monthLabel(row.period) : fmt(categoryValue(col.id, row[col.id]), col.unit),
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
            node("span", fmt(categoryValue(col.id, row[col.id]), col.unit), "segment-badge"),
          );
        }
        const evidence = row._evidence?.[col.id];
        if (evidence) {
          cell.title = "Расчёт по доступным наблюдениям выбранной группы";
          if (col.id === "approval_rate" && evidence.status === "AVAILABLE") {
            cell.title = "Одобрено " + evidence.numerator + " из " + evidence.denominator + " заявок в текущем отборе";
          }
          if (evidence.status === "FORECAST") {
            cell.append(node("small", "Прогноз на " + evidence.coverage + " · " + evidence.sample + " кредитов", "forecast-detail"));
          } else if (forecastStatus[evidence.status] && row[col.id] === null) {
            cell.title = forecastStatus[evidence.status];
            if (evidence.status !== "FORECAST_NOT_APPLICABLE") cell.replaceChildren(node("small", cell.title));
          }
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
  const unit = unitLabel(column.unit) || column.unit;
  return unit && !column.title.trimEnd().endsWith(" " + unit) ? column.title + ", " + unit : column.title;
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
const temporalSegmentPalette = [...palette, "#8e623e", "#354cb0", "#a94473", "#5c782e"];
const chartMarkerPaths = [
  "M -3.5 0 a 3.5 3.5 0 1 0 7 0 a 3.5 3.5 0 1 0 -7 0",
  "M 0 -4 L 4 0 L 0 4 L -4 0 Z",
  "M -3 -3 H 3 V 3 H -3 Z",
  "M 0 -4 L 4 3 H -4 Z",
  "M -4 -3 H 4 L 0 4 Z",
  "M -4 -1 H -1 V -4 H 1 V -1 H 4 V 1 H 1 V 4 H -1 V 1 H -4 Z",
];

function chartMarker(index, color) {
  const ns = "http://www.w3.org/2000/svg";
  const path = chartMarkerPaths[index];
  const marker = document.createElementNS(ns, path ? "path" : "text");
  marker.setAttribute("fill", color);
  if (path) marker.setAttribute("d", path);
  else {
    marker.textContent = String(index + 1);
    marker.setAttribute("text-anchor", "middle");
    marker.setAttribute("dominant-baseline", "central");
    marker.setAttribute("font-size", "9");
    marker.setAttribute("font-weight", "bold");
    marker.setAttribute("stroke", "white");
    marker.setAttribute("stroke-width", "2");
    marker.setAttribute("paint-order", "stroke");
  }
  return marker;
}

function isBarMetric(id) {
  return ["amount", "count", "bad_amount", "bad_count"].includes(catalog.metrics[id]?.op)
    || id.endsWith(":contribution");
}

function renderChartLegend(metrics, segments, grouped) {
  if (!metrics.some(({series}) => series.size)) return;

  const legend = node("section", undefined, "chart-legend");
  legend.setAttribute("aria-label", "Легенда графика");
  $("legend").prepend(legend);
  let hovered = null;
  let focused = null;
  let highlighted = null;
  function updateHighlight() {
    const active = hovered ?? focused;
    highlighted?.classList.remove("chart-series-highlighted");
    active?.classList.add("chart-series-highlighted");
    $("chart").classList.toggle("chart-has-highlight", Boolean(active));
    highlighted = active;
  }
  function swatch(column, key, entry, text) {
    if (!entry) {
      const missing = node("span", text ? text + " —" : "—", "muted");
      missing.title = "Нет доступных значений";
      return missing;
    }
    const button = node("button", undefined, "chart-legend-entry");
    button.type = "button";
    button.setAttribute("aria-label", metricColumnTitle(column) + " · " + segments.get(key));
    const sample = node("span", undefined, entry.bars ? "legend-bar" : "legend-line");
    sample.setAttribute("aria-hidden", "true");
    sample.style.setProperty("--series-color", entry.color);
    if (entry.markerIndex !== null) {
      const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      icon.setAttribute("viewBox", "-7 -7 14 14");
      icon.append(chartMarker(entry.markerIndex, entry.color));
      sample.append(icon);
    }
    button.append(sample);
    if (text) button.append(text);
    button.addEventListener("pointerenter", () => {
      hovered = entry.plot;
      updateHighlight();
    });
    button.addEventListener("pointerleave", () => {
      hovered = null;
      updateHighlight();
    });
    button.addEventListener("focus", () => {
      focused = entry.plot;
      updateHighlight();
    });
    button.addEventListener("blur", () => {
      focused = null;
      updateHighlight();
    });
    button.addEventListener("click", () => button.focus());
    return button;
  }

  if (metrics.length === 1 || segments.size === 1) {
    const list = node("div", undefined, "chart-legend-list");
    legend.append(list);
    if (metrics.length === 1 && segments.size === 1) {
      const {column, series} = metrics[0];
      const [key, label] = segments.entries().next().value;
      const title = metricColumnTitle(column) + (grouped ? " · " + label : "");
      list.append(swatch(column, key, series.get(key), title));
    } else if (metrics.length === 1) {
      const {column, series} = metrics[0];
      list.append(node("strong", metricColumnTitle(column)));
      for (const [key, label] of segments) list.append(swatch(column, key, series.get(key), label));
    } else {
      const [key, label] = segments.entries().next().value;
      list.append(node("strong", label));
      for (const {column, series} of metrics)
        list.append(swatch(column, key, series.get(key), metricColumnTitle(column)));
    }
    return;
  }

  const wrapper = node("div", undefined, "chart-legend-scroll");
  const table = node("table", undefined, "chart-legend-table");
  table.setAttribute("aria-label", "Метрики по сегментам");
  const header = table.createTHead().insertRow();
  const axis = node("th", "Метрика");
  axis.scope = "col";
  header.append(axis);
  for (const label of segments.values()) {
    const cell = node("th", label);
    cell.scope = "col";
    header.append(cell);
  }
  const body = table.createTBody();
  for (const {column, series} of metrics) {
    const row = body.insertRow();
    const metric = node("th", metricColumnTitle(column));
    metric.scope = "row";
    row.append(metric);
    for (const key of segments.keys())
      row.insertCell().append(swatch(column, key, series.get(key)));
  }
  wrapper.append(table);
  legend.append(wrapper);
}
function renderChart() {
  $("chart").replaceChildren();
  $("chart").classList.remove("chart-has-highlight");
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
  const legendSegments = new Map();
  for (const row of source.rows) {
    const key = segmentKey(row);
    if (!legendSegments.has(key)) legendSegments.set(key, segmentLabel(row));
  }
  const segmentColors = new Map(
    [...legendSegments.keys()].sort().map((key, index) => [key, temporalSegmentPalette[index]]),
  );
  const barIds = ids.filter(isBarMetric);
  const lineIds = ids.filter(id => !isBarMetric(id));
  const legendMetrics = [];
  ids.forEach((id, index) => {
    const column = source.columns.find((item) => item.id === id);
    if (!column) return;
    const series = renderMetricChart(column, index, ids, units, scales, source, {
      segmentColors, barIds, lineIds,
    });
    legendMetrics.push({column, series: series ?? new Map()});
  });
  renderChartLegend(legendMetrics, legendSegments, plan.groups.length > 0);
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
        const period = (plan.view === "calendar" ? "Срез · " : "Винтаж · ") + monthLabel(date);
        hit.dataset.chartPeriod = date;
        hit.dataset.chartTooltip = period + "\n\n" + source.rows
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
function renderMetricChart(col, metricIndex, ids, units, scales, source, {segmentColors, barIds, lineIds}) {
  const {id} = col;
  if (!source.rows.length) {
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
  const bars = barIds.includes(id),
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
  const elem = (tag, attrs, text, parent = svg) => {
    const e = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, String(v));
    if (text !== undefined) e.textContent = text;
    parent.append(e);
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
  for (const [key, points] of series) {
    const color = segmentColors.get(key);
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
  const barSlot = Math.min(52, ((W - L - R) / Math.max(1, dates.length)) * 0.82) / Math.max(1, barIds.length);
  const barOffset = (barIds.indexOf(id) - (barIds.length - 1) / 2) * barSlot;
  const stackLevels = new Map();
  const plotted = new Map();
  const markerIndex = bars ? null : lineIds.indexOf(id);
  const shade = bars ? (barIds.indexOf(id) * 42) / Math.max(1, barIds.length - 1) : 0;
  for (const [key, points] of series) {
    const baseColor = segmentColors.get(key);
    const color = shade ? `color-mix(in srgb, ${baseColor}, black ${shade}%)` : baseColor;
    if (!points.some(point => Number.isFinite(point[id]))) continue;
    const label = segmentLabel(points[0]);
    const displayKey = col.title + (plan.groups.length ? " · " + label : "");
    const plot = elem("g", {class: "chart-series", "aria-label": displayKey});
    plotted.set(key, {color, bars, markerIndex, plot});
    for (let i = 0; i < points.length; i++) {
      const p = points[i];
      if (!Number.isFinite(p[id])) continue;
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
        }, undefined, plot);
        const title = document.createElementNS(ns, "title");
        title.textContent =
          displayKey + " · " + p.period + " · " + fmt(p[id], col.unit);
        rect.append(title);
      } else {
        if (i && Number.isFinite(points[i - 1][id])) {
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
          }, undefined, plot);
        }
        const breached = anomalyOverlay?.report.rows?.some(
          (r) =>
            r.flag === true &&
            r.date === p.period &&
            plan.groups.every((g) => r.groups[g.field] === p[g.field]),
        );
        const dot = chartMarker(markerIndex, breached ? "#c03a38" : color);
        dot.setAttribute("transform", `translate(${x} ${y})${breached ? " scale(1.45)" : ""}`);
        if (id === forecastId && !breached) {
          dot.setAttribute("fill", "white");
          dot.setAttribute("stroke", color);
          dot.setAttribute("stroke-width", "1.8");
        }
        plot.append(dot);
        const title = document.createElementNS(ns, "title");
        title.textContent =
          displayKey + " · " + p.period + " · " + fmt(p[id], col.unit);
        dot.append(title);
      }
    }
  }
  const combined = $("chart").querySelector("svg");
  if (combined) combined.append(...svg.childNodes);
  else $("chart").append(svg);
  return plotted;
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
    history: r.values.map((v, i) => monthLabel(r.window[i]) + " · " + fmt(v, unit)).join(" → "),
    change: r.change,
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
  if (flat.some(row => row.change != null)) {
    const relative = report.rule.op.startsWith("relative_");
    columns.push({id: "change", title: "Изменение", unit: relative ? "ratio" : unit === "ratio" ? "percentage_points" : unit});
  }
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
      if (!plan.metrics.every(id => catalog.metrics[id]?.family === "application")) {
        plan.filters = plan.filters.filter(filter => filter.field !== decisionField());
        plan.groups = plan.groups.filter(group => group.field !== decisionField());
      }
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
$("bucketPreset").onchange = () => applyBucketPreset($("groupField").value, $("bucketPreset").value);
for (const id of ["bucketWidth", "bucketOrigin"]) {
  $(id).oninput = () => { $("bucketPreset").value = ""; };
}
function nextMonthStart(month) {
  const [year, number] = month.split("-").map(Number);
  return Number(number === 12 ? year + 1 : year).toString().padStart(4, "0") +
    "-" + String(number === 12 ? 1 : number + 1).padStart(2, "0") + "-01";
}
$("groupField").onchange = () => configureGroupField($("groupField").value);
function addBand(band = null) {
  const row = node("div", undefined, "band-row");
  const isDate = fieldSpec($("groupField").value)?.type === "DATE";
  const saved = band ? [band.label, band.lower, band.upper] : ["", null, null];
  ["Название", "От (включая)", "До (не включая)"].forEach(
    (placeholder, index) => {
      const input = node("input");
      input.setAttribute("aria-label", placeholder);
      input.placeholder = index ? placeholder : "Название (необязательно)";
      if (index) {
        input.type = isDate ? "date" : "number";
        if (!isDate) input.step = "any";
      }
      input.value = saved[index] ?? "";
      row.append(input);
      if (index && $("groupField").value === catalog.tables.loans.fields.origination_date.name) {
        const months = [...new Set((controls.fields[$("groupField").value]?.values || [])
          .map(date => date.slice(0, 7)))];
        if (!months.length) return;
        const picker = node("select");
        picker.setAttribute("aria-label", index === 1 ? "С месяца выдачи" : "По месяц выдачи включительно");
        picker.add(new Option(index === 1 ? "С месяца" : "По месяц включительно", ""));
        const boundary = month => index === 1 ? month + "-01" : nextMonthStart(month);
        for (const month of months) picker.add(new Option(monthLabel(month), month));
        const syncMonth = () => { picker.value = months.find(month => boundary(month) === input.value) || ""; };
        picker.onchange = () => { input.value = picker.value ? boundary(picker.value) : ""; };
        input.oninput = syncMonth;
        syncMonth();
        const wrapper = node("div", undefined, "band-date-bound");
        input.replaceWith(wrapper);
        wrapper.append(input, picker);
      }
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
    if (!Number.isFinite(group.width) || group.width <= 0) {
      notify("Введите положительный шаг интервала.");
      return;
    }
  }
  if (kind === "bands")
    group.bands = [...$("bandRows").children]
      .filter((row) =>
        [...row.querySelectorAll("input")].some((input) =>
          input.value.trim(),
        ),
      )
      .map((row) => {
        const inputs = row.querySelectorAll("input");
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
function renderDiscoveryTable(target, data) {
  if (!data.rows?.length) {
    target.append(node("p", "В текущем отборе нет групп с повышенной просрочкой и достаточной базой."));
    return;
  }
  const metric = catalog.metrics[data.metric];
  const columns = [
    {id: "segment", title: "Условия группы"},
    {id: "metric_value", title: metric?.selection_label || metric?.title || data.metric, unit: metric?.unit || "ratio"},
    {id: "benchmark", title: "Сопоставимая база", unit: metric?.unit || "ratio"},
    {id: "delta", title: "Отклонение", unit: "percentage_points"},
    {id: "confidence", title: "95% интервал разницы"},
    {id: "sample_n", title: "Кредиты", unit: "count"},
    {id: "effective_sample", title: "Эффективная база", unit: "count"},
    {id: "top3_exposure_share", title: "Доля трёх крупнейших выдач", unit: "ratio"},
    {id: "excess_bad_exposure", title: "Избыток просрочки, ₽", unit: "RUB"},
    {id: "actions", title: "Действия"},
  ];
  const entries = data.rows.map((row, index) => ({
    ...row, index, segment: row.predicate.map(filterSummary).join(" · "),
    confidence: row.uncertainty ? [row.uncertainty.lower, row.uncertainty.upper]
      .map(value => fmt(value, "percentage_points")).join("–") : null,
  }));
  const wrap = node("div", undefined, "table-scroll discovery-results");
  let sort = {id: "excess_bad_exposure", direction: -1};
  function draw() {
    const ordered = [...entries].sort((a, b) => {
      const first = a[sort.id], second = b[sort.id];
      const delta = typeof first === "number" && typeof second === "number"
        ? first - second : String(first ?? "").localeCompare(String(second ?? ""), "ru");
      return sort.direction * delta;
    });
    const result = table(columns, ordered);
    result.querySelectorAll("thead th").forEach((heading, index) => {
      const column = columns[index];
      if (column.id === "actions") return;
      const selected = column.id === sort.id;
      if (selected) heading.setAttribute("aria-sort", sort.direction === 1 ? "ascending" : "descending");
      const arrow = node("span", selected ? (sort.direction === 1 ? "↑" : "↓") : "↕", "table-sort-arrow");
      arrow.setAttribute("aria-hidden", "true");
      const button = node("button", column.title, "table-sort");
      button.type = "button";
      button.append(arrow);
      button.onclick = () => {
        sort = {id: column.id, direction: selected ? -sort.direction : 1};
        draw();
        wrap.querySelectorAll("thead th")[index].querySelector("button").focus();
      };
      heading.replaceChildren(button);
    });
    result.querySelectorAll("tbody tr").forEach((tr, displayIndex) => {
      const row = ordered[displayIndex];
      const cell = tr.lastElementChild;
      const actions = node("div", undefined, "discovery-actions");
      const conditions = [row, ...(row.alternatives || [])];
      const conditionChoice = node("select");
      if (conditions.length > 1) {
        conditionChoice.setAttribute("aria-label", "Равнозначные условия группы");
        conditions.forEach((option, index) => conditionChoice.add(new Option(option.predicate.map(filterSummary).join(" · "), index)));
        tr.firstElementChild.replaceChildren(conditionChoice);
      }
      if (data.analysis_id) {
        for (const [title, action] of [["Открыть винтажи", "drill_down"], ["Сохранить сегмент", "save"]]) {
          const button = node("button", title);
          button.type = "button";
          button.onclick = () => {
            const name = action === "save" ? prompt("Имя сегмента") : "";
            if (action === "save" && !name?.trim()) return;
            portfolioAction({kind: "segment", action, analysis_id: data.analysis_id,
                             row: row.index, alternative: Number(conditionChoice.value), name: name || ""}, target).catch(error => notify(error.message));
          };
          actions.append(button);
        }
        const monitor = node("button", "Черновик мониторинга");
        monitor.type = "button";
        monitor.onclick = () => portfolioAction({
          kind: "monitor_rule", action: "draft", name: ("Наблюдение: " + row.segment).slice(0, 100),
          metric: data.metric, predicate: conditions[Number(conditionChoice.value)].predicate, rule_type: "threshold",
        }, target).catch(error => notify(error.message));
        actions.append(monitor);
      }
      cell.replaceChildren(actions);
    });
    wrap.replaceChildren(result);
  }
  draw();
  target.append(wrap);
}

function renderOperator(kind, data, toolResult = null) {
  if (!data) return;
  if (kind==='segment'&&data.analysis_id&&data.provenance?.plan?.request?.kind)kind=data.provenance.plan.request.kind;
  const titles={sample:data.grain==='application'?'Выборка заявок':'Выборка кредитов',discover_segments:'Группы с повышенной просрочкой',consecutive_deterioration:'Три последовательных ухудшения',early_warning:'Факт первой просрочки на MOB1',partner_diagnostics:'Показатели по разрезу «Партнёр»',segment:'Сохранённый сегмент',monitor_rule:'Правило мониторинга',economic_availability:'Доступность экономики'};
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
  if (kind === 'discover_segments') {
    renderDiscoveryTable(target, data);
    return;
  }
  if(data.as_of) target.append(node('p','Данные на '+data.as_of,'muted'));
  if(data.rows?.some(r=>r.predicate)) target.append(node('p','Условия строк дополняют выбранные фильтры. Размер базы и сравнение показаны в таблице.','muted'));
  if (data.warnings) data.warnings.forEach(w=>target.append(node('p',w.includes('FD is observed')?'FD — наблюдаемая задержка на MOB1. Незрелый NPL@4MOB не заменяется прогнозом.':w.includes('Association')?'Сегменты могут пересекаться; их вклад нельзя просто складывать. Связь не доказывает причину.':w.includes('Monotonic')?'Последовательное изменение описывает наблюдения, но само по себе не доказывает причину.':w.includes('Impact is excess')?'Вклад показывает превышение суммы просрочки, а не прогноз будущих потерь.':w,'muted')));
  if (data.forecast_status) target.append(node('p','Прогноз NPL@4MOB: '+(data.forecast_status==='unavailable'?'недоступен — валидированная модель не подключена':data.forecast_status))); 
  if (kind==='sample') target.append(node('p','Показано '+data.returned_count+' из '+data.eligible_count+(data.grain==='application'?' подходящих заявок.':' подходящих договоров.')));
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
      consecutive_deterioration:[['segment_label','Условия группы'],['months','Месяцы'],['measurements','Четыре значения'],['transitions','Три изменения'],['samples','n по месяцам'],['trend','Ухудшение подряд']],
      early_warning:[['cohort','Винтаж'],['segment_label','Условия группы'],['current_mob','MOB','count'],['observed','Факт MOB1','ratio'],['reference_value','Ориентир на MOB1','ratio'],['delta','Отклонение','percentage_points'],['sample_n','Кредитов','count'],['comparison_n','Кредитов в ориентире','count'],['mature_metric','Факт NPL30+@4']],
      partner_diagnostics:[['partner_id','Партнёр'],['application_range','Месяцы заявок'],['risk_range','Винтажи выдач и NPL'],['mix','Вклад состава','percentage_points'],['within','Вклад внутри групп','percentage_points'],['applications','Заявки','count'],['approval_rate','Одобрение','ratio'],['loans','Зрелые выдачи','count'],['risk_value','Зрелый риск','ratio'],['volume_delta','Δ выдач','count'],['risk_delta','Δ риска','percentage_points'],['economy','Экономика']],
      segment:rows.every(row => row.expression)?[['id','Название'],['segment_label','Условия'],['version','Версия']]:null,
      economic_availability:[['metric','Метрика'],['availability','Доступность'],['dependencies','Необходимые данные']],
      monitor_rule:data.evidence?[['metric','Метрика'],['observed_value','Значение','ratio'],['sample_n','Наблюдений','count'],['availability','Состояние']]:[['name','Название'],['metric','Метрика'],['rule_type','Условие'],['availability','Статус']]
    }[kind] || Object.keys(rows[0]).filter(k=>!['predicate','points','uncertainty','value'].includes(k)).map(k=>[k,label(k)]);
    const groupLabel = row => (row.predicate || row.expression || []).map(filterSummary).join(" · ") || "Текущий отбор";
    const display=rows.map(r=>({...r, ...(kind==="sample" && data.grain==="application" && decisionField() in r
      ? {[decisionField()]:catalog.decision[String(r[decisionField()])] || r[decisionField()]} : {}), segment_label:groupLabel(r),
      months:r.dates?.map(d=>d.slice(0,7)).join(' → '),
      measurements:r.values?.map(v=>fmt(v,'ratio')).join(' → '),
      transitions:r.deltas?.map(v=>fmt(v,'percentage_points')).join(' / '),
      samples:r.n_by_period?.join(' / '),trend:r.is_consecutive_deterioration?'Да':'Не подтверждено',
      observed:r.early_metric?.value,reference_value:r.reference?.value,
      mature_metric:r.npl30_4mob?.status==='IMMATURE_COHORT'?'Не созрел':'—',
      application_range:r.application_periods?.map(monthLabel).join(", "),
      risk_range:r.periods?.map(monthLabel).join(" → "),
      mix:r.decomposition?.mix,within:r.decomposition?.within,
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
      if (kind === "partner_diagnostics" && row.decomposition?.status === "AVAILABLE") {
        const sameVolume = row.volume_delta === 0 ? " · число выдач не изменилось" : "";
        block.append(node("p", "Изменение NPL " + fmt(row.risk_delta, "percentage_points") + sameVolume +
          " · состав " + fmt(row.decomposition.mix, "percentage_points") +
          " · внутри групп " + fmt(row.decomposition.within, "percentage_points")));
        (row.decomposition.components || []).forEach((component, componentIndex) => {
          if (!component.predicate) return;
          const open = node("button", "Открыть подгруппу · " + component.predicate.map(filterSummary).join(" · "));
          open.onclick = () => portfolioAction({
            kind: "segment", action: "drill_down", analysis_id: data.analysis_id, row: index,
            component: componentIndex,
          }, toolResult).catch(error => notify(error.message));
          block.append(open);
        });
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
  const draft=data.monitor_draft||(data.status==='DRAFT'?data:null);
  if (draft) {
    target.append(evidenceDetails('Проверить черновик правила',draft));
    const activate=node('button','Активировать проверенное правило');activate.onclick=()=>portfolioAction({kind:'monitor_rule',action:'activate',monitor_id:draft.monitor_id}, toolResult).catch(e=>notify(e.message));target.append(activate);
  }
  if (!target.closest('#tool-discovery')) {
    target.append(evidenceDetails('Технические детали расчёта', data.provenance || data));
  }
}
async function loadPortfolioAlerts() {
  const data=await api('/api/alerts');const target=$('alertCards');target.replaceChildren();
  $('alertPanel').hidden=!data.alerts.length;
  for (const alert of data.alerts) {
    const card=node('div',undefined,'source');card.dataset.alertId=alert.id;
    card.append(node('strong',alert.type==='breached'?'Порог нарушен':'Восстановление'),node('p',(alert.name||'Мониторинг')+' · '+(alert.evaluation.as_of||'Дата проверки не указана')+' · '+fmt(alert.evaluation.value,'ratio')));
    const evaluation = alert.evaluation;
    const periods = evaluation.periods || [];
    const change = {NEW_PERIOD: "Новый период", HISTORY_REVISED: "Пересмотр истории"}[evaluation.change_type];
    if (periods.length) card.append(node("p", [
      change, "Снимок " + evaluation.as_of,
      (evaluation.period_basis === "reporting" ? "Срезы " : "Винтажи ") +
        [...new Set([periods[0], periods.at(-1)])].map(monthLabel).join(" — "),
    ].filter(Boolean).join(" · ")));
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
    setMetricOptions(select, ids.map(id => [id, catalog.metrics[id]]));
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
function populateFeatureCheckboxes(fieldset, items, defaults) {
  const signature = JSON.stringify(items);
  if (fieldset.dataset.fields === signature) return;
  const selected = new Set(fieldset.dataset.fields
    ? [...fieldset.querySelectorAll("input:checked")].map(input => input.value)
    : defaults);
  fieldset.dataset.fields = signature;
  fieldset.querySelectorAll("label").forEach(element => element.remove());
  for (const {value, title} of items) {
    const option = node("label"), checkbox = node("input");
    checkbox.type = "checkbox";
    checkbox.value = value;
    checkbox.checked = selected.has(value);
    option.append(checkbox, title);
    fieldset.append(option);
  }
}
function populateContextActions() {
  if (!catalog) return;
  const fields = Object.entries(catalog.tables.loans.fields)
    .filter(([role, spec]) => catalog.dimensions.includes(spec.name) && spec.present !== false
      && (spec.discovery_enabled ?? ["channel", "score", "product", "new_repeat",
          "region", "partner_id", "original_term_months", "policy_version"].includes(role)))
    .map(([role, spec]) => ({value: role, title: label(spec.name)}));
  populateFeatureCheckboxes($("discoveryFeatures"), fields, ["channel", "score"]);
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
    setMetricOptions(select, metrics);
    const available = new Set(metrics.map(([key]) => key));
    const defaultMetric = id === "attributesMetric"
      ? (plan.view === "calendar" ? "dpd30_account_rate" : "npl30_4mob_account_rate")
      : (plan.view === "calendar" ? "dpd30_balance_rate" : "npl30_4mob");
    select.value = available.has(previous) ? previous
      : (available.has(defaultMetric) ? defaultMetric : plan.metrics.find(key => available.has(key))) || metrics[0]?.[0] || "";
  }
  for (const [index, id] of ["pairFirst", "pairSecond"].entries()) {
    const select = $(id), previous = select.value;
    select.replaceChildren(...fields.map(field => new Option(label(field), field)));
    select.value = fields.includes(previous) ? previous : fields[index] || "";
  }
  populateFeatureCheckboxes($("attributesFields"), fields.map(field => ({value: field, title: label(field)})), fields);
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
let researchTooltipOwner = null;

function hideResearchTooltip() {
  if (!researchTooltipOwner) return;
  researchTooltipOwner.removeAttribute("aria-describedby");
  researchTooltipOwner = null;
  chartTooltip.hidden = true;
}

function bindResearchTooltip(element, lines) {
  const show = (x, y) => {
    hideResearchTooltip();
    researchTooltipOwner = element;
    element.setAttribute("aria-describedby", chartTooltip.id);
    chartTooltip.textContent = lines.filter(Boolean).join("\n");
    chartTooltip.hidden = false;
    const rect = chartTooltip.getBoundingClientRect();
    chartTooltip.style.left = Math.max(8, Math.min(x + 12, window.innerWidth - rect.width - 8)) + "px";
    chartTooltip.style.top = Math.max(8, Math.min(y + 12, window.innerHeight - rect.height - 8)) + "px";
  };
  element.addEventListener("pointerenter", event => show(event.clientX, event.clientY));
  element.addEventListener("pointermove", event => show(event.clientX, event.clientY));
  element.addEventListener("focus", () => {
    const rect = element.getBoundingClientRect();
    show(rect.left, rect.bottom);
  });
  for (const event of ["pointerleave", "blur", "click"]) {
    element.addEventListener(event, () => {
      if (researchTooltipOwner === element) hideResearchTooltip();
    });
  }
}

function researchHoverLines(data, metricId, fields, row) {
  const metric = data.columns.find(column => column.id === metricId);
  const evidence = row._evidence[metricId];
  const details = row._research;
  return [
    ...fields.map(field => label(field) + " = " + categoryValue(field, row[field])),
    metric.title + " · " + fmt(row[metricId], metric.unit),
    evidence.interval && "95% интервал · " + evidence.interval.map(value => fmt(value, metric.unit)).join("–"),
    "Наблюдений · " + fmt(evidence.sample, "count"),
    Number.isFinite(details?.bad_count) && "С просрочкой · " + fmt(details.bad_count, "count"),
    Number.isFinite(details?.issued) && "Сумма выдач · " + fmt(details.issued, "RUB") + " ₽",
    fields.length === 1 && Number.isFinite(evidence.woe) && "WoE · " + evidence.woe.toFixed(2),
    evidence.sample < 50 && "Мало данных",
    fields.length === 2 ? "Клик добавит оба условия в отбор" : "Клик добавит условие в отбор",
  ];
}

const researchRefreshers = new Map();

function trackResearch(output, button, compute) {
  const state = {button, compute, context: null, running: false};
  researchRefreshers.set(output, state);
  return refreshResearchResult(output, state);
}

function refreshOpenResearch() {
  if (!analysis || !session) return;
  if (!$("tool-pairs").hidden && !researchRefreshers.has($("pairRanking"))) showPairSuggestions();
  for (const [output, state] of researchRefreshers) {
    if (!output.closest('[role="tabpanel"]')?.hidden) refreshResearchResult(output, state);
  }
}

async function refreshResearchResult(output, state) {
  if (!session || !plan || state.running || state.context === researchContext()) return;
  state.running = true;
  if (state.button) state.button.disabled = true;
  if (output.contains(researchTooltipOwner)) hideResearchTooltip();
  output.hidden = false;
  output.inert = true;
  output.setAttribute("aria-busy", "true");
  const loading = node("p", output.childElementCount ? "Обновляем расчёт…" : "Выполняется расчёт…", "research-loading muted");
  output.prepend(loading);
  let context;
  try {
    await calculationFinished;
    context = researchContext();
    const base = structuredClone(plan);
    const snapshot = base.snapshot_id || analysis?.snapshot_id;
    if (!snapshot) throw new Error("Сначала откройте анализ на опубликованных данных.");
    const render = await state.compute(base, snapshot, context);
    if (researchRefreshers.get(output) === state && researchContext() === context) render();
  } catch (error) {
    if (researchRefreshers.get(output) === state && researchContext() === context) {
      output.replaceChildren(node("p", error.message));
    }
  } finally {
    loading.remove();
    if (researchRefreshers.get(output) === state) {
      state.context = context;
      state.running = false;
      if (state.button) state.button.disabled = false;
      output.inert = false;
      output.removeAttribute("aria-busy");
      if (researchContext() !== context && !output.closest('[role="tabpanel"]')?.hidden) {
        refreshResearchResult(output, state);
      }
    }
  }
}

function researchVisual(data, metricId, fields, context) {
  if (!data.rows.length) return null;
  const metric = data.columns.find(column => column.id === metricId);
  const values = data.rows.map(row => row[metricId]).filter(Number.isFinite);
  if (!values.length) return null;
  const maximum = Math.max(...values);
  const minimum = Math.min(...values);
  const reference = data.reference?.value;
  const heat = value => {
    if (!Number.isFinite(value) || !Number.isFinite(reference)) return "";
    const extent = Math.max(Math.abs(maximum - reference), Math.abs(minimum - reference));
    const strength = extent ? 65 * Math.abs(value - reference) / extent : 0;
    const direction = catalog.metrics[metricId]?.worse_direction;
    const color = direction === "decrease" ? (value < reference ? "#e36669" : "#679edf")
      : direction === "increase" ? (value > reference ? "#e36669" : "#679edf") : "#679edf";
    return `color-mix(in srgb, ${color} ${strength}%, white)`;
  };
  function select(row) {
    const evidence = row._evidence[metricId];
    const sample = evidence.sample;
    const status = {PRELIMINARY: "Предварительно", MISSING_OBSERVATION: "Не хватает срезов",
                    NO_OBSERVATIONS: "Нет наблюдений", ZERO_DENOMINATOR: "Нулевая база"}[evidence.status];
    const button = node("button", fmt(row[metricId], metric.unit), "research-visual-value");
    button.type = "button";
    button.append(node("small", fmt(sample, "count") + " шт."));
    if (status) button.append(node("small", status));
    button.dataset.researchLabel = fields.map(field => row[field]).join(" × ");
    button.setAttribute("aria-label", button.dataset.researchLabel + " · " + button.textContent);
    bindResearchTooltip(button, researchHoverLines(data, metricId, fields, row));
    button.onclick = () => applyResearchConditions(button, row._conditions, context);
    if (sample >= 50 && row._evidence[metricId].status === "AVAILABLE") button.style.background = heat(row[metricId]);
    return button;
  }
  const box = node("div", undefined, "research-visual");
  if (Number.isFinite(reference)) box.append(node("p", "Текущий отбор: " + fmt(reference, metric.unit), "muted"));
  if (fields.length === 1) {
    const intervalEdges = data.rows.flatMap(row => row._evidence[metricId].interval || []);
    const peak = Math.max(Math.abs(maximum), Math.abs(minimum), Math.abs(reference || 0),
                          ...intervalEdges, Number.EPSILON);
    for (const row of data.rows) {
      const item = node("div", undefined, "research-attribute");
      const bar = node("span", undefined, "research-attribute-track");
      const fill = node("span", undefined, "research-attribute-bar");
      fill.style.width = (Number.isFinite(row[metricId]) ? 100 * Math.abs(row[metricId]) / peak : 0) + "%";
      fill.style.background = row[metricId] === reference ? "#c1ccd1" : heat(row[metricId]) || "#c1ccd1";
      bar.append(fill);
      if (Number.isFinite(reference) && Math.abs(reference) <= peak) {
        const marker = node("span", undefined, "research-reference-mark");
        marker.style.left = 100 * Math.abs(reference) / peak + "%";
        marker.title = "Текущий отбор: " + fmt(reference, metric.unit);
        bar.append(marker);
      }
      const interval = row._evidence[metricId].interval;
      if (interval) {
        const mark = node("span", undefined, "research-interval-mark");
        mark.style.left = 100 * interval[0] / peak + "%";
        mark.style.width = 100 * (interval[1] - interval[0]) / peak + "%";
        mark.title = "95% интервал: " + interval.map(value => fmt(value, metric.unit)).join("–");
        bar.append(mark);
      }
      bindResearchTooltip(item, researchHoverLines(data, metricId, fields, row));
      item.append(node("span", row[fields[0]]), bar, select(row));
      box.append(item);
    }
  } else {
    const [vertical, horizontal] = fields;
    const columns = [...new Set(data.rows.map(row => row[horizontal]))];
    const rows = new Map();
    for (const cell of data.rows) {
      if (!rows.has(cell[vertical])) rows.set(cell[vertical], new Map());
      rows.get(cell[vertical]).set(cell[horizontal], cell);
    }
    if (rows.size * columns.length > 1000) {
      box.append(node("p", "Слишком много сочетаний для тепловой карты. Сузьте отбор или выберите более крупные группы."));
      return box;
    }
    const matrix = node("table", undefined, "research-heatmap");
    matrix.setAttribute("aria-label", "Тепловая карта: " + fields.map(label).join(" × "));
    const header = matrix.createTHead().insertRow();
    header.append(node("th", label(vertical) + " × " + label(horizontal)));
    for (const column of columns) {
      const cell = node("th", column);
      cell.scope = "col";
      header.append(cell);
    }
    const body = matrix.createTBody();
    for (const [name, cells] of rows) {
      const row = body.insertRow();
      const heading = node("th", name);
      heading.scope = "row";
      row.append(heading);
      for (const column of columns) {
        const cell = row.insertCell();
        cell.append(cells.has(column) ? select(cells.get(column)) : node("span", "—"));
      }
    }
    box.append(matrix);
  }
  return box;
}
async function applyResearchConditions(button, conditions, context, planPatch = {}) {
  const result = button.closest(".tool-results");
  await calculationFinished;
  if (!result?.contains(button)) return;
  if (researchContext() !== context) {
    refreshOpenResearch();
    return;
  }
  const filters = [...plan.filters];
  for (const condition of conditions) {
    if (!filters.some(filter => JSON.stringify(filter) === JSON.stringify(condition))) filters.push(condition);
  }
  if (filters.length > 30) {
    notify("Достигнут предел в 30 условий. Уберите лишние условия отбора.");
    return;
  }
  plan = {...plan, ...planPatch, filters};
  renderPlan();
  await calculate();
  refreshOpenResearch();
}
function runResearchTool(form, metric, groupSets) {
  const result = form.dataset.result ? $(form.dataset.result) : form.nextElementSibling;
  const button = form.querySelector("button[type=submit]");
  result.hidden = false;
  if (!groupSets.length || groupSets.some(fields => fields.some(field => !field) || new Set(fields).size !== fields.length)) {
    result.replaceChildren(node("p", "Выберите хотя бы один признак. Для карты нужны два разных признака."));
    return;
  }
  return trackResearch(result, button, async (basePlan, snapshot, context) => {
    const requestPlan = {...basePlan, snapshot_id: snapshot, metrics: [metric], statistics: [], rank_metric: null};
    const isAttributes = form.id === "attributesForm";
    const groups = groupSets.flat().map(field => {
      if (!isAttributes || !numericField(field) || basePlan.groups.some(group => group.field === field)) {
        return researchGroup(basePlan, field);
      }
      const preset = numericBuckets(field, 10);
      return preset ? {field, kind: "bucket", ...preset} : researchGroup(basePlan, field);
    });
    const response = await api("/api/analysis-tools/run", {
      method: "POST",
      body: JSON.stringify({
        plan: isAttributes ? requestPlan : {...requestPlan, groups},
        operation: isAttributes ? {kind: "attribute_cards", features: groups} : {kind: "group_table"},
      }),
    });
    const cards = isAttributes ? response.data.cards : [{data: response.data}];
    const results = [];
    for (const [index, {data}] of cards.entries()) {
      const fields = groupSets[index];
      const heading = fields.map(label).join(" × ");
      const section = node("section", undefined, "research-card");
      const iv = data.information_value;
      section.append(node("h3", Number.isFinite(iv) ? heading + " · IV " + iv.toFixed(3) : heading));
      const content = node("div");
      section.append(content);
      function draw(card) {
        const visual = researchVisual(card, metric, fields, context);
        content.replaceChildren(visual || node("p", "В текущем отборе нет доступных значений выбранной метрики."));
        if (!isAttributes || card.total_groups <= card.page_size) return;
        const navigation = node("div", undefined, "control-row");
        const first = card.offset + 1;
        const last = card.offset + card.rows.length;
        navigation.append(node("small", `Группы ${first}–${last} из ${card.total_groups}`));
        for (const [title, offset, disabled] of [
          ["Назад", card.offset - card.page_size, !card.offset],
          ["Дальше", last, last >= card.total_groups],
        ]) {
          const pageButton = node("button", title);
          pageButton.type = "button";
          pageButton.disabled = disabled;
          pageButton.onclick = async () => {
            for (const control of navigation.querySelectorAll("button")) control.disabled = true;
            try {
              const page = await api("/api/analysis-tools/run", {method: "POST", body: JSON.stringify({
                plan: requestPlan,
                operation: {kind: "attribute_cards", features: [groups[index]], offset, page_size: card.page_size},
              })});
              if (content.isConnected && researchContext() === context) draw(page.data.cards[0].data);
            } catch (error) {
              draw(card);
              content.append(node("p", error.message));
            }
          };
          navigation.append(pageButton);
        }
        content.append(navigation);
      }
      draw(data);
      results.push({section, iv: iv ?? -1});
    }
    return () => {
      result.classList.toggle("research-cards", groupSets.length > 1);
      result.replaceChildren(...results.sort((a,b) => b.iv-a.iv).map(item => item.section));
    };
  });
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

function showPairSuggestions() {
  const output = $("pairRanking");
  const first = $("pairFirst"), second = $("pairSecond");
  if (!analysis) return;
  const openPair = ([vertical, horizontal]) => {
    first.value = vertical;
    second.value = horizontal;
    $("pairsForm").requestSubmit();
  };
  trackResearch(output, null, async (base, snapshot) => {
    const metric = $("pairsMetric").value;
    const available = new Set([...first.options].map(option => option.value));
    const priorities = ["score", "partner_id", "channel", "new_repeat", "region", "original_term_months", "policy_version"]
      .map(role => catalog.tables.loans.fields[role]?.name);
    const fields = [...new Set([first.value, second.value, ...priorities, ...available])]
      .filter(field => available.has(field)).slice(0, 8);
    if (fields.length < 2) {
      return () => output.replaceChildren(node("p", "Для предложений нужны хотя бы два признака."));
    }
    if (!catalog.metrics[metric]?.worse_direction) {
      return () => output.replaceChildren(node("p", "Предложения доступны для метрик с заданным направлением ухудшения."));
    }
    const response = await api("/api/analysis-tools/run", {
      method: "POST",
      body: JSON.stringify({
        plan: {...base, snapshot_id: snapshot, metrics: [metric], statistics: [], rank_metric: null},
        operation: {kind: "pair_rank", features: fields.map(field => researchGroup(base, field))},
      }),
    });
    const rows = response.data.rows;
    if (!rows.length) {
      return () => output.replaceChildren(node("p", "Нет пар с ухудшением метрики и достаточной базой."));
    }
    const showAmount = rows.some(row => row.excess_amount !== null);
    const showCount = rows.some(row => row.excess_count !== null);
    const columns = [{id: "pair", title: "Пара"}, {id: "worst", title: "Худшая ячейка"},
      {id: "reference", title: "Ориентир отбора", unit: catalog.metrics[metric].unit}];
    if (showCount) columns.push({id: "numerator", title: "Факт, шт.", unit: "count"});
    if (showAmount || showCount) columns.push(showAmount
      ? {id: "excess_amount", title: "Сверх ориентира, ₽", unit: "RUB"}
      : {id: "excess_count", title: "Сверх ориентира, шт.", unit: "number"});
    const ranking = table(columns, rows.map(row => ({
      ...row,
      pair: row.fields.map(label).join(" × "),
      worst: fmt(row.value, catalog.metrics[metric].unit) + " · " + fmt(row.sample, "count") + " шт.",
    })));
    ranking.querySelectorAll("tbody tr").forEach((row, index) => {
      const entry = rows[index];
      const select = node("button", row.firstElementChild.textContent, "suggested-pair-button");
      select.type = "button";
      select.onclick = () => openPair(entry.fields);
      bindResearchTooltip(select, [
        ...entry.fields.map((field, i) => label(field) + " = " + categoryValue(field, entry.worst_values[i])),
        catalog.metrics[metric].title + " · " + fmt(entry.value, catalog.metrics[metric].unit),
        "Наблюдений · " + fmt(entry.sample, "count"),
      ]);
      row.firstElementChild.replaceChildren(select);
    });
    return () => {
      output.replaceChildren(node("h3", "Предложенные пары"), ranking);
      if (!researchRefreshers.has($("pairsResult")) && !$("pairsForm").dataset.manualAxes) {
        openPair(rows[0].fields);
      }
    };
  });
}
$("pairsMetric").onchange = showPairSuggestions;
for (const id of ["pairFirst", "pairSecond"]) {
  $(id).addEventListener("change", () => { $("pairsForm").dataset.manualAxes = "true"; });
}

$("riskTreeForm").onsubmit = event => {
  event.preventDefault();
  const form = event.currentTarget, output = form.nextElementSibling;
  const button = form.querySelector("button");
  const depth = Number(form.elements.depth.value);
  const minLeaf = Number(form.elements.minimum.value);
  trackResearch(output, button, async (base, snapshot, context) => {
    if (base.view === "calendar") throw new Error("Переключитесь на «Винтажи», чтобы выбрать период выдач.");
    const response = await api("/api/analysis-tools/run", {
      method: "POST",
      body: JSON.stringify({
        snapshot_id: snapshot, plan: base, operation: {kind: "risk_tree", depth, min_leaf: minLeaf},
      }),
    });
    const tree = response.data.tree;
    return () => {
      if (tree) renderRiskTree(output, tree, context, response.data.snapshot_id);
      else output.replaceChildren(node("p", response.data.reason));
    };
  });
};
function renderRiskTree(output, tree, context, snapshot) {
  const leafPlan = {view: "segments", metrics: ["npl30_4mob_account_rate"], mature_only: true,
                    rank_metric: null, top_n: null, contribution: false, snapshot_id: snapshot};
  const leaves = [];
  const graph = node("div", undefined, "risk-tree");
  const pathText = branch => branch.conditions.map(filterSummary).join(" · ") || "Текущий отбор";
  function visit(branch) {
    if (!branch.children.length) leaves.push(branch);
    const block = node("div", undefined, "risk-tree-branch");
    const item = node("button", branch.conditions.length
      ? filterSummary(branch.conditions.at(-1)) : "Текущий отбор", "risk-tree-node");
    item.type = "button";
    item.setAttribute("aria-label", pathText(branch));
    const composition = branch.composition;
    const categories = composition ? [
      ...composition.values.map(value => categoryValue(composition.field, value)),
      ...(composition.count > composition.values.length ? ["ещё " + (composition.count - composition.values.length)] : []),
      ...(composition.has_missing ? ["не заполнено"] : []),
    ] : [];
    bindResearchTooltip(item, [
      pathText(branch), categories.length ? "Состав · " + label(composition.field) + " · " + categories.join(", ") : "", "NPL30+@4 доля кол-ва % · " + fmt(branch.value, "ratio"),
      "95% интервал · " + branch.interval.map(value => fmt(value, "ratio")).join("–"),
      "Кредитов · " + fmt(branch.sample, "count"), "С просрочкой · " + fmt(branch.bad, "count"),
      "Выдачи · " + fmt(branch.issued, "RUB") + " ₽ · " + fmt(tree.issued ? branch.issued / tree.issued : 0, "ratio") + " от отбора",
    ]);
    item.append(node("small", fmt(branch.value, "ratio") + " · " + fmt(branch.sample, "count") + " кредитов"));
    const color = branch.value > tree.value ? "#ee8084" : "#8ebcec";
    const strength = Math.min(72, 35 * Math.abs(branch.value - tree.value) / Math.max(tree.value, .02));
    item.style.background = `color-mix(in srgb, ${color} ${strength}%, #f2f5f6)`;
    if (branch.conditions.length) {
      item.onclick = () => applyResearchConditions(item, branch.conditions, context, leafPlan);
    } else item.setAttribute("aria-disabled", "true");
    block.append(item);
    if (branch.children.length) {
      const children = node("div", undefined, "risk-tree-children");
      for (const child of branch.children) {
        const childBlock = visit(child);
        childBlock.style.flexGrow = child.issued || child.sample;
        children.append(childBlock);
      }
      block.append(children);
    }
    return block;
  }
  graph.append(visit(tree));
  const columns = [
    {id: "path", title: "Условия ветки"}, {id: "risk", title: "NPL30+ на MOB4", unit: "ratio"},
    {id: "interval", title: "95% интервал"}, {id: "sample", title: "Кредиты", unit: "count"},
    {id: "bad", title: "С DPD30+", unit: "count"}, {id: "issued", title: "Выдачи, ₽", unit: "RUB"},
  ];
  const ranked = leaves.sort((a, b) => b.value - a.value);
  const leafTable = table(columns, ranked.map(leaf => ({
    ...leaf, path: pathText(leaf), risk: leaf.value, interval: leaf.interval.map(v => fmt(v, "ratio")).join("–"),
  })));
  leafTable.querySelectorAll("tbody tr").forEach((row, index) => {
    if (!ranked[index].conditions.length) return;
    const action = node("button", pathText(ranked[index]));
    action.type = "button";
    action.onclick = () => applyResearchConditions(action, ranked[index].conditions, context, leafPlan);
    row.firstElementChild.replaceChildren(action);
  });
  const scroll = node("div", undefined, "table-scroll");
  scroll.append(leafTable);
  output.replaceChildren(
    node("p", "NPL30+ на MOB4 по количеству. Ширина ветки показывает сумму выдач.", "muted"), graph, scroll,
  );
}

const toolTabs = [...document.querySelectorAll('.analysis-tool-tabs [role="tab"]')];
function selectToolTab(active) {
  for (const tab of toolTabs) {
    const selected = tab === active;
    tab.setAttribute('aria-selected', String(selected));
    tab.tabIndex = selected ? 0 : -1;
    $(tab.getAttribute('aria-controls')).hidden = !selected;
  }
  hideResearchTooltip();
  if (active.id === 'tab-pairs' && !researchRefreshers.has($('pairRanking'))) showPairSuggestions();
  refreshOpenResearch();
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

const forecastStatus = {
  FORECAST_NOT_APPLICABLE: "Прогноз доступен после первого месяца и до вызревания",
  FORECAST_OUTSIDE_MODEL_SCOPE: "Для продукта в текущем отборе модель не проверена",
  FORECAST_MODEL_UNAVAILABLE: "Нет модели для этого снимка",
  FORECAST_INSUFFICIENT_DATA: "Недостаточно наблюдений для прогноза",
  IMMATURE_COHORT: "Кредиты ещё не достигли четвёртого месяца",
  INSUFFICIENT_SAMPLE: "Недостаточно кредитов для сигнала",
  BREACHED: "Выше порога",
  OK: "В пределах порога",
  ACTUAL_IMMATURE: "Кредиты ещё не достигли четвёртого месяца",
  ACTUAL_SCOPE_UNAVAILABLE: "На новом снимке недоступны условия сохранённого отбора",
  ACTUAL_BASIS_CHANGED: "Состав кредитов отличается от базы прогноза",
  ACTUAL_DEFINITION_CHANGED: "Изменилась версия фактической метрики",
  ACTUAL_OBSERVATION_MISSING: "Не хватает наблюдений для фактического NPL",
};
const forecastId = "npl30_4mob_account_forecast";

async function forecastAction(button, work) {
  const output = $("tool-early").querySelector(".tool-results");
  output.hidden = false;
  output.replaceChildren(node("p", "Выполняется расчёт…"));
  button.disabled = true;
  try {
    await calculationFinished;
    await work(output);
  } catch (error) {
    output.replaceChildren(node("p", error.message));
  } finally {
    button.disabled = false;
  }
}

async function openForecastView(savedPlan) {
  await calculationFinished;
  plan = structuredClone(savedPlan);
  chartMetrics = [...plan.metrics];
  chartMetricsKey = "portfolio_chart:" + session.id + ":vintage";
  renderPlan();
  await calculate();
  $("analysisPanel").scrollIntoView({block: "start"});
}

function renderForecastRows(output, entries, saved) {
  if (!entries.length) {
    output.replaceChildren(node("p", saved ? "Сохранённых прогнозов пока нет." : "Нет винтажей, для которых можно проверить прогноз."));
    return;
  }
  const columns = [
    {id: "period", title: "Винтаж", unit: "date"}, {id: "segment", title: "Сегмент"},
    {id: "as_of", title: "Дата прогноза"},
    {id: "forecast", title: "Прогноз NPL30+@4 по количеству", unit: "ratio"},
    {id: "threshold", title: "Порог", unit: "ratio"},
    {id: "delta", title: "Разница", unit: "percentage_points"},
    {id: "sample", title: "Кредиты", unit: "count"},
    {id: "status_label", title: "Состояние"}, {id: "action", title: "Действие"},
  ];
  const result = table(columns, entries.map(entry => ({
    ...entry, segment: entry.segment || "Текущий отбор",
    status_label: forecastStatus[entry.status] || entry.status,
  })));
  result.querySelectorAll("tbody tr").forEach((row, index) => {
    const entry = entries[index];
    const open = node("button", "Открыть винтаж");
    open.type = "button";
    open.onclick = () => openForecastView(entry.open_plan);
    row.lastElementChild.replaceChildren(open);
    if (entry.forecast === null) return;
    const verify = node("button", "Сверить с фактом");
    verify.type = "button";
    verify.onclick = () => forecastAction(verify, async target => {
      const response = await api("/api/analysis-tools/run", {
        method: "POST",
        body: JSON.stringify({
          plan: {...plan, snapshot_id: null},
          operation: {kind: "forecast_compare", analysis_id: entry.analysis_id, row: entry.index},
        }),
      });
      const item = response.data.rows[0];
      target.replaceChildren(
        node("p", "Прогноз от " + item.forecast_as_of + " · " + fmt(item.forecast, "ratio")),
        node("p", item.actual === null ? forecastStatus[item.status]
          : "Факт на " + item.actual_as_of + " · " + fmt(item.actual, "ratio")
            + " · разница " + fmt(item.difference, "percentage_points")),
      );
      if (item.actual !== null) {
        const show = node("button", "Открыть факт в винтажах");
        show.type = "button";
        show.onclick = () => openForecastView(item.open_plan);
        target.append(show);
      }
    });
    row.lastElementChild.append(verify);
  });
  const scroll = node("div", undefined, "table-scroll");
  scroll.append(result);
  output.replaceChildren(scroll);
}

$("runEarly").onclick = () => forecastAction($("runEarly"), async output => {
  const threshold = $("forecastThreshold"), minimum = $("earlyMin");
  if (!threshold.value || !threshold.checkValidity() || !minimum.value || !minimum.checkValidity()) {
    throw new Error("Введите порог от 0 до 100% и допустимое число кредитов.");
  }
  if (plan.view === "calendar") throw new Error("Сначала выберите период выдач во «Винтажах».");
  const response = await api("/api/analysis-tools/run", {
    method: "POST",
    body: JSON.stringify({plan: {...plan, snapshot_id: plan.snapshot_id || analysis?.snapshot_id}, operation: {
      kind: "forecast_signals", threshold: Number(threshold.value) / 100, min_n: Number(minimum.value),
    }}),
  });
  const artifact = response.data;
  renderForecastRows(output, artifact.rows.map((row, index) => ({
    ...row, index, as_of: artifact.as_of, analysis_id: artifact.analysis_id,
  })), false);
});
$("savedForecasts").onclick = () => forecastAction($("savedForecasts"), async output => {
  renderForecastRows(output, await api("/api/forecasts"), true);
});

$('runTrend').onclick=()=>contextAction($('runTrend'),{kind:'consecutive_deterioration',metric:$('trendMetric').value,group_scope:'current_context',min_n:Number($('trendMin').value)});
$("runDiscovery").onclick = () => {
  const button = $("runDiscovery");
  const features = [...$("discoveryFeatures").querySelectorAll("input:checked")].map(input => input.value);
  if (!features.length || features.length > 6) {
    const output = $("tool-discovery").querySelector(".tool-results");
    output.hidden = false;
    output.replaceChildren(node("p", "Выберите от одного до шести признаков."));
    return;
  }
  contextAction(button, {kind: "discover_segments", metric: $("discoveryMetric").value, features});
};
document.querySelector('[data-operation="sample"]').onclick = event => contextAction(event.currentTarget, {kind:'sample', source:'loans'});
loadPortfolioAlerts().catch(()=>{});

$("refreshSnapshot").onclick = async () => {
  try {
    await calculationFinished;
    await refreshStatus();
    catalog = await api("/api/catalog");
    await portfolioAction({kind: "analysis", actions: []});
    await Promise.all([refreshMonitors(), loadPortfolioAlerts()]);
  } catch (error) {
    notify(error.message);
  }
};
window.addEventListener("focus", async () => {
  if (!session || !status) return;
  try {
    const latest = await api("/api/status");
    if (latest.data.revision >= (status.data.revision || 0)) {
      status.data = latest.data;
      renderResultMeta();
    }
  } catch { /* Keep the current snapshot label while the service is unavailable. */ }
});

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
        card.append(node("p",(current.change_type==="HISTORY_REVISED"?"До исправления: ":"Предыдущая проверка: ")+(previous.as_of||"дата не указана")+" · "+fmt(previous.value,catalog.metrics[monitor.metric]?.unit),"muted"));
      } else card.append(node("p",previous?"Новых сопоставимых значений нет.":"Первая проверка; предыдущих данных для сравнения нет.","muted"));
    }
    card.append(open, details);area.append(card);
  }
}
