const nplPattern = /^npl(\d+)_(\d+)mob(?:_(amount|count|account_rate|account_forecast))?$/;
const variants = {
  ratio: ["доля суммы %", 0],
  amount: ["сумма", 1],
  count: ["кол-во", 2],
  account_rate: ["доля кол-ва %", 3],
  account_forecast: ["прогноз доли кол-ва %", 4],
};

function nplDisplay(id) {
  const match = typeof id === "string" && nplPattern.exec(id);
  if (!match) return null;
  const [, dpd, mob, variant = "ratio"] = match;
  const group = `NPL${dpd}+@${mob}`;
  const [suffix, order] = variants[variant];
  return {group, order, title: group + " " + suffix};
}

export function applyMetricPresentation(payload) {
  function visit(value, key) {
    if (!value || typeof value !== "object") return;
    const metric = nplDisplay(value.id || key);
    if (metric && typeof value.title === "string") {
      value.title = metric.title;
      if (typeof value.family === "string") value.selection_label = metric.title;
    }
    for (const [name, item] of Object.entries(value)) visit(item, name);
  }
  visit(payload);
  return payload;
}

export function metricGroups(entries) {
  const groups = [];
  const families = new Map();
  for (const entry of entries) {
    const metric = nplDisplay(entry[0]);
    if (!metric) {
      groups.push({title: null, entries: [entry]});
      continue;
    }
    if (!families.has(metric.group)) {
      const family = {title: metric.group, entries: []};
      families.set(metric.group, family);
      groups.push(family);
    }
    families.get(metric.group).entries.push(entry);
  }
  for (const group of families.values()) {
    group.entries.sort(([first], [second]) => nplDisplay(first).order - nplDisplay(second).order);
  }
  return groups;
}

export function setMetricOptions(select, entries, fallbackLabel = metric => metric.selection_label || metric.title) {
  select.replaceChildren();
  for (const group of metricGroups(entries)) {
    const options = group.entries.map(([id, metric]) =>
      new Option(nplDisplay(id)?.title || fallbackLabel(metric), id));
    if (group.title && options.length > 1) {
      const section = document.createElement("optgroup");
      section.label = group.title;
      section.append(...options);
      select.append(section);
    } else select.append(...options);
  }
}
