/* Trace center. Workbench routing, request and display primitives are shared with app.js. */
const traceLabels = {
  sdk: "SDK", http: "HTTP", import: "导入", "import-legacy": "导入",
  complete: "采集完整", empty: "已确认空轨迹", partial: "部分采集",
  collecting: "正在采集", missing: "未采集", ok: "成功", error: "失败",
  completed: "完成", failed: "失败", cancelled: "已取消",
};
const traceTabs = { overview: "概览", input: "Input", output: "Output", metadata: "Metadata", error: "Error", json: "JSON" };
const traceIcons = { agent: "◈", llm: "✦", tool: "⚒", skill: "◇", retrieval: "⌕", workflow: "⌘", node: "◉", function: "ƒ" };
const unknownTrace = "未采集";
const traceValue = (value) => value == null ? unknownTrace : value;
const traceMs = (value) => Number.isFinite(value) ? Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 }).format(value) + " ms" : unknownTrace;
const traceBadge = (value) => badge(
  ["complete", "ok", "completed"].includes(value) ? "pass" :
    ["error", "failed", "cancelled"].includes(value) ? "fail" : "unknown",
  traceLabels[value] || traceValue(value),
);
const spanKey = (span) => span.source + "/" + span.span_id;
const projection = { serial: 0, key: "", view: "tree", tab: "overview", closed: new Set(), filters: {} };
let traceImport;

function traceHref(ref = {}) {
  const { agent_id, trace_id, span_id, source, snapshot_id, field_path } = ref;
  const params = new URLSearchParams(Object.entries({ agent_id, trace_id, span_id, source, snapshot_id, field_path })
    .filter(([, value]) => value != null && value !== ""));
  return "#trace" + (params.size ? "?" + params : "");
}

function workbenchHref(trace, trial = false) {
  const params = new URLSearchParams({ run_id: trace.run_id });
  if (trial) {
    params.set("case_id", trace.case_id);
    params.set("trial_id", trace.trial_id);
  }
  return "#workbench?" + params;
}

const traceSegment = value => value === "." ? "!dot" : value === ".." ? "!dotdot" : escId(value);

function tracePath(ref, part = "") {
  return "/traces/" + traceSegment(ref.agent_id) + "/" + traceSegment(ref.trace_id) + part;
}

function currentTraceParams() {
  return Object.fromEntries(new URLSearchParams(location.hash.split("?")[1] || ""));
}

function traceError(error) {
  $("trace-error").hidden = false;
  $("trace-error").textContent = [error.message, ...error.reasons || []].join(" ");
}

function traceBusy(isBusy) {
  $("view-trace").setAttribute("aria-busy", String(isBusy));
  $("trace-loading").hidden = !isBusy;
}

async function openTraceRoute() {
  const params = currentTraceParams();
  const serial = ++projection.serial;
  $("trace-error").hidden = true;
  traceBusy(true);
  try {
    if (!params.agent_id || !params.trace_id) {
      projection.key = "";
      $("trace-detail").hidden = true;
      $("trace-list").hidden = false;
      await loadTraceList(serial);
    } else {
      $("trace-list").hidden = true;
      $("trace-detail").hidden = true;
      await loadTraceDetail(params, serial);
    }
  } catch (error) {
    if (serial === projection.serial) traceError(error);
  } finally {
    if (serial === projection.serial) traceBusy(false);
  }
}

async function loadTraceList(serial) {
  const filter = Object.fromEntries(Array.from(new FormData($("trace-filters")))
    .filter(([, value]) => value).map(([key, value]) =>
      [key, ["start", "end"].includes(key) ? new Date(value).toISOString() : value]));
  const offset = projection.offset || 0;
  const stats = { ...filter };
  delete stats.sort;
  const [list, summary] = await Promise.all([
    api("/traces?" + query({ ...filter, offset, limit: 20 })),
    api("/traces/summary?" + query(stats)),
  ]);
  if (serial !== projection.serial) return;
  const metrics = [
    ["Trace 总数", summary.trace_count], ["完整采集率", summary.complete_rate == null ? "—" : percent(summary.complete_rate)],
    ["异常 Trace", summary.anomaly_count], ["平均耗时", traceMs(summary.average_duration_ms)], ["Span 总数", summary.span_count],
  ];
  $("trace-metrics").innerHTML = metrics.map(([title, value]) =>
    '<div class="panel trace-stat"><span>' + e(title) + "</span><strong>" + e(value) + "</strong></div>").join("");
  $("trace-list-rows").innerHTML = list.items.map(row => {
    const experiment = row.run_id ? '<a class="text-link" href="' + e(workbenchHref(row)) + '">' +
      e(short(row.run_id)) + '</a><small class="row-meta">' + e(short(row.trial_id)) + "</small>" : "—";
    return '<tr><td><a class="text-link" title="' + e(row.trace_id) + '" href="' + e(traceHref(row)) + '">' +
      e(short(row.trace_id)) + '</a><small class="row-meta">' + e(row.sources.map(source => traceLabels[source]).join(" / ") || unknownTrace) +
      "</small></td><td>" + e(row.agent_id) + "</td><td>" + e(traceValue(row.declared_version || row.agent_version)) +
      "</td><td>" + experiment + "</td><td>" + row.span_count + "</td><td>" + traceBadge(row.execution_status) +
      "</td><td>" + traceBadge(row.collection_status) + "</td><td>" + e(traceMs(row.duration_ms)) + "</td><td>" +
      e(traceValue(row.token_usage)) + "</td><td>" + e(timeLabel(row.created_at)) +
      '</td><td><a class="text-link" download href="/api/v1' + e(tracePath(row, "/export")) + '">导出</a></td></tr>';
  }).join("") || '<tr><td class="empty-cell" colspan="11">当前筛选没有 Trace。</td></tr>';
  $("trace-page-range").textContent = list.total ? (list.offset + 1) + "–" + (list.offset + list.items.length) + " / " + list.total : "0 条";
  $("trace-prev").disabled = list.offset === 0;
  $("trace-next").disabled = list.offset + list.limit >= list.total;
}

async function loadTraceDetail(params, serial) {
  const snapshot = params.snapshot_id ? "?" + query({ snapshot_id: params.snapshot_id }) : "";
  const identity = tracePath(params) + snapshot;
  if (projection.key !== identity) {
    projection.closed.clear();
    projection.tab = "overview";
    projection.view = "tree";
    $("trace-span-filters").reset();
    const [trace, spans] = await Promise.all([api(tracePath(params) + snapshot), api(tracePath(params, "/spans") + snapshot)]);
    if (serial !== projection.serial) return;
    Object.assign(projection, { key: identity, trace, spans: spans.items });
  }
  if (!projection.trace) return;
  const span = projection.spans.find(row => row.span_id === params.span_id && (!params.source || row.source === params.source))
    || projection.spans[0];
  if (params.field_path) {
    const field = params.field_path.split(/[.\[]/, 1)[0];
    projection.tab = Object.hasOwn(traceTabs, field) ? field : "json";
  }
  projection.fieldPath = params.field_path;
  projection.selected = span ? spanKey(span) : null;
  renderTraceHeader(projection.trace, snapshot);
  renderTraceSpans();
  $("trace-detail").hidden = false;
  if (params.span_id && span?.span_id !== params.span_id) traceError(new RequestError("此证据版本中没有指定 Span。"));
  await selectTraceSpan(span, serial);
}

function traceAttributes(entries) {
  return '<dl class="detail-list trace-attributes">' + entries.map(([key, value]) =>
    "<div><dt>" + e(key) + "</dt><dd>" + e(traceValue(value)) + "</dd></div>").join("") + "</dl>";
}

function renderTraceHeader(trace, snapshot) {
  const links = trace.run_id ? '<a class="text-link" href="' + e(workbenchHref(trace, true)) +
    '">查看 Trial</a><a class="text-link" href="' + e(workbenchHref(trace)) + '">查看实验</a>' : "";
  const source = trace.sources.map(item => traceLabels[item]).join(" / ");
  $("trace-detail-header").innerHTML = '<div class="panel-heading"><div><h2>' + e(trace.trace_id) +
    "</h2><p>" + e(source || unknownTrace) + '</p></div><div class="toolbar">' +
    traceBadge(trace.execution_status) + traceBadge(trace.collection_status) + '</div></div>' +
    traceAttributes([
      ["Agent / 版本", trace.agent_id + " / " + traceValue(trace.agent_version)],
      ["Agent 自报版本", trace.declared_version],
      ["Run ID", trace.run_id], ["Trial ID", trace.trial_id], ["整体耗时", traceMs(trace.duration_ms)],
      ["已收到 / 预期 Span", trace.received_span_count + " / " + traceValue(trace.expected_span_count)],
      ["历史事件", trace.legacy_event_count], ["证据版本", currentTraceParams().snapshot_id || "最新"],
    ]) + '<div class="toolbar trace-actions">' + links +
    '<a class="text-link" href="#agents?' + e(query({ agent_id: trace.agent_id })) + '">查看 Agent</a>' +
    '<a class="text-link" download href="/api/v1' + e(tracePath(trace, "/export") + snapshot) + '">导出 Trace</a>' +
    (snapshot ? '<a class="text-link" href="' + e(traceHref(trace)) + '">查看最新证据</a>'
      : '<button class="text-button" data-trace-command="raw" type="button">脱敏原始证据</button>') +
    (trace.run_id ? '<button class="text-button" data-trace-command="rescore" type="button">选择快照重评分</button>' : "") +
    "</div>";
}

function traceSpanRow(span, display) {
  const active = spanKey(span) === projection.selected;
  const issue = { missing_parent: "父 Span 缺失", cycle: "父子循环", unreachable: "无法连接根节点" }[span.integrity_issue];
  const icon = traceIcons[span.type.toLowerCase()] || "·";
  const toggle = display.children ? '<button class="trace-expand" type="button" data-trace-toggle="' + e(spanKey(span)) +
    '" aria-expanded="' + !projection.closed.has(spanKey(span)) + '" aria-label="' +
    e((projection.closed.has(spanKey(span)) ? "展开 " : "折叠 ") + span.name) +
    '">' + (projection.closed.has(spanKey(span)) ? "▸" : "▾") + "</button>" : '<span class="trace-expand" aria-hidden="true"></span>';
  return '<div class="trace-span-row' + (active ? " is-selected" : "") + (span.status === "error" || issue ? " is-error" : "") +
    '" style="--trace-indent:' + Math.min(12, display.depth || 0) + '">' + toggle +
    '<button type="button" class="trace-span-select" data-trace-span="' + e(spanKey(span)) + '" aria-pressed="' + active +
    '"><span class="trace-icon" aria-hidden="true">' + e(icon) + '</span><span class="trace-node-name"><strong>' +
    e(span.name) + '</strong><small>' + e([span.type, traceLabels[span.status] || span.status,
      issue || (span.legacy ? "#" + span.seq : null)].filter(Boolean).join(" · ")) +
    "</small></span>" + (display.bar || "") + "<small>" + e(traceMs(span.duration_ms)) + "</small></button></div>";
}

function renderTraceSpans() {
  const filters = Object.fromEntries(new FormData($("trace-span-filters")));
  const spans = projection.spans || [];
  const match = (span) => (!filters.q || span.name.toLocaleLowerCase().includes(filters.q.toLocaleLowerCase())) &&
    (!filters.type || span.type.toLocaleLowerCase().includes(filters.type.toLocaleLowerCase())) &&
    (!filters.status || span.status === filters.status);
  const filtered = Object.values(filters).some(Boolean);
  const timed = spans.filter(span => Number.isFinite(Date.parse(span.start_time)) && Number.isFinite(Date.parse(span.end_time)));
  const legacy = spans.filter(span => span.legacy);
  const treeSpans = spans.filter(span => !span.legacy && !span.integrity_issue);
  const anomalies = spans.filter(span => !span.legacy && span.integrity_issue);

  let output;
  if (projection.view === "timeline") {
    const start = Math.min(...timed.map(span => Date.parse(span.start_time)));
    const finish = Math.max(...timed.map(span => Date.parse(span.end_time)));
    const duration = Math.max(finish - start, 1);
    const waterfall = timed.filter(match).sort((a, b) => a.start_time.localeCompare(b.start_time)).map(span => {
      const left = (Date.parse(span.start_time) - start) / duration * 100;
      const width = (Date.parse(span.end_time) - Date.parse(span.start_time)) / duration * 100;
      const title = span.start_time + " → " + span.end_time;
      const bar = '<span class="trace-waterfall" title="' + e(title) + '"><i style="--left:' + left + '%;--width:' + width + '%"></i></span>';
      return traceSpanRow(span, { bar });
    }).join("");
    output = waterfall ? '<div class="trace-scale"><span>0 ms</span><span>' + e(traceMs(finish - start)) +
      '</span></div>' + waterfall : '<p class="trace-empty">当前节点没有时间线数据。</p>';
  } else if (filtered) {
    output = treeSpans.filter(match).map(span => traceSpanRow(span, {})).join("");
  } else {
    const groups = new Map();
    for (const span of treeSpans) {
      const parent = span.parent_span_id == null ? "" : span.source + "/" + span.parent_span_id;
      if (!groups.has(parent)) groups.set(parent, []);
      groups.get(parent).push(span);
    }
    const sorted = group => group.sort((a, b) => (a.start_time || "").localeCompare(b.start_time || "") ||
      a.name.localeCompare(b.name));
    const pending = sorted(groups.get("") || []).reverse().map(span => ({ span, depth: 0 }));
    const rows = [];
    while (pending.length) {
      const { span, depth } = pending.pop();
      const children = groups.get(spanKey(span)) || [];
      rows.push(traceSpanRow(span, { depth, children: children.length }));
      if (!projection.closed.has(spanKey(span))) {
        for (const child of sorted(children).reverse()) pending.push({ span: child, depth: depth + 1 });
      }
    }
    output = rows.join("");
  }
  if (projection.view === "tree" && anomalies.some(match)) {
    output += "<h3 class='trace-group'>关系异常</h3>" + anomalies.filter(match).map(span => traceSpanRow(span, {})).join("");
  }
  if (legacy.some(match)) {
    output += "<h3 class='trace-group'>历史事件</h3>" + legacy.filter(match).sort((a, b) => a.seq - b.seq)
      .map(span => traceSpanRow(span, {})).join("");
  }
  $("trace-span-rows").innerHTML = output || '<p class="trace-empty">当前无可展示的节点。</p>';
  for (const button of $("trace-view-switch").querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(button.dataset.traceViewMode === projection.view));
  }
}

function traceFieldValue(span, path) {
  const segments = Array.from(path.matchAll(/(?:^|\.)([\w-]+)|\[(?:(\d+)|("(?:[^"\\]|\\.)*"))\]/g),
    ([, property, index, quoted]) => quoted ? JSON.parse(quoted) : property ?? index);
  return segments.reduce((value, key) => value != null && Object.hasOwn(value, key) ? value[key] : undefined, span);
}

function renderTraceSpan() {
  const span = projection.span;
  $("trace-selected-name").textContent = span?.name || "Span 详情";
  const buttons = Object.entries(traceTabs).map(([key, name]) =>
    '<button type="button" class="button secondary" data-span-tab="' + key + '" aria-pressed="' +
    (key === projection.tab) + '">' + e(name) + "</button>");
  $("trace-span-tabs").innerHTML = span ? buttons.join("") : "";
  let content = '<p class="trace-empty">没有可查看的 Span。</p>';
  if (span && projection.tab === "overview") {
    content = traceAttributes([["Span ID", span.span_id], ["类型", span.type], ["来源", traceLabels[span.source]],
      ["父 Span", span.legacy ? unknownTrace : span.parent_span_id ?? "根节点"],
      ["耗时", traceMs(span.duration_ms)], ["执行状态", traceLabels[span.status] || span.status],
      ["开始时间", span.start_time], ["结束时间", span.end_time], ["模型", span.model_name],
      ["工具", span.tool_name], ["Skill", span.skill_name], ["Token", span.token_usage]]);
  } else if (span) {
    const full = projection.tab === "json" ? span : span[projection.tab];
    const field = projection.fieldPath;
    const focused = field ? traceFieldValue(span, field) : undefined;
    const fieldPanel = field && focused !== undefined
      ? '<div class="trace-field"><code>' + e(field) + '</code><pre class="json-display">' +
        e(JSON.stringify(focused, null, 2)) + "</pre></div>" : "";
    content = fieldPanel + '<pre class="json-display">' +
      (full === undefined ? unknownTrace : e(JSON.stringify(full, null, 2))) + "</pre>";
  }
  $("trace-span-content").innerHTML = content;
}

async function selectTraceSpan(row, serial) {
  projection.span = null;
  if (!row) { renderTraceSpan(); return; }
  const params = currentTraceParams();
  const path = tracePath(params, "/spans/" + traceSegment(row.span_id));
  const details = { span_source: row.source };
  if (params.snapshot_id) details.snapshot_id = params.snapshot_id;
  const span = await api(path + "?" + query(details));
  if (serial !== projection.serial) return;
  projection.span = span;
  renderTraceSpan();
}

$("trace-filters").addEventListener("submit", event => {
  event.preventDefault();
  projection.offset = 0;
  openTraceRoute();
});
$("trace-clear").addEventListener("click", () => {
  $("trace-filters").reset();
  projection.offset = 0;
  openTraceRoute();
});
$("trace-prev").addEventListener("click", () => { projection.offset -= 20; openTraceRoute(); });
$("trace-next").addEventListener("click", () => { projection.offset += 20; openTraceRoute(); });
$("trace-span-filters").addEventListener("input", renderTraceSpans);
$("trace-span-filters").addEventListener("submit", event => event.preventDefault());

$("view-trace").addEventListener("click", event => {
  const button = event.target.closest("button");
  if (!button) return;
  const key = button.dataset.traceSpan;
  const toggle = button.dataset.traceToggle;
  const mode = button.dataset.traceViewMode;
  const tab = button.dataset.spanTab;
  const command = button.dataset.traceCommand;
  if (key) {
    const row = projection.spans.find(span => spanKey(span) === key);
    projection.fieldPath = null;
    const params = currentTraceParams();
    location.hash = traceHref({ ...params, span_id: row.span_id, source: row.source, field_path: null });
  } else if (toggle) {
    if (projection.closed.has(toggle)) projection.closed.delete(toggle);
    else projection.closed.add(toggle);
    renderTraceSpans();
    Array.from($("trace-span-rows").querySelectorAll("[data-trace-toggle]")).find(control => control.dataset.traceToggle === toggle)?.focus();
  } else if (mode) {
    projection.view = mode;
    renderTraceSpans();
  } else if (tab) {
    projection.tab = tab;
    renderTraceSpan();
    $("trace-span-tabs").querySelector('[data-span-tab="' + tab + '"]')?.focus();
  } else if (command === "import") {
    $("trace-import-form").reset();
    $("trace-import-preview").replaceChildren();
    $("trace-import-submit").hidden = true;
    $("trace-import-error").hidden = true;
    traceImport = null;
    $("trace-import-dialog").showModal();
  } else if (command === "raw") {
    $("trace-raw-dialog").showModal();
    loadRawTrace(0);
  } else if (command === "rescore") {
    $("trace-rescore-dialog").showModal();
    $("trace-rescore-error").hidden = true;
    $("trace-rescore-choice").value = currentTraceParams().snapshot_id || "latest";
  }
});

async function loadRawTrace(offset) {
  const output = $("trace-raw-output");
  output.textContent = "正在读取…";
  try {
    const rows = await api(tracePath(projection.trace, "/raw") + "?" + query({ offset, limit: 8 }));
    output.textContent = JSON.stringify(rows.items, null, 2);
    $("trace-raw-prev").disabled = offset === 0;
    $("trace-raw-next").disabled = offset + 8 >= rows.total;
    $("trace-raw-dialog").dataset.offset = offset;
    $("trace-raw-range").textContent = rows.total ? (offset + 1) + "–" + (offset + rows.items.length) + " / " + rows.total : "0 批次";
  } catch (error) { output.textContent = error.message; }
}
$("trace-raw-prev").addEventListener("click", () => loadRawTrace(Number($("trace-raw-dialog").dataset.offset) - 8));
$("trace-raw-next").addEventListener("click", () => loadRawTrace(Number($("trace-raw-dialog").dataset.offset) + 8));

$("trace-import-form").addEventListener("input", () => {
  traceImport = null;
  $("trace-import-submit").hidden = true;
  $("trace-import-preview").replaceChildren();
});
$("trace-import-form").addEventListener("submit", event => {
  event.preventDefault();
  const confirm = event.submitter.id === "trace-import-submit";
  action(async () => {
    if (confirm && traceImport) {
      await api("/traces/import", traceImport);
      $("trace-import-dialog").close();
      projection.offset = 0;
      await openTraceRoute();
      return;
    }
    const file = $("trace-import-file").files[0];
    if (!file || file.size > 8 * 1024 * 1024) throw new RequestError("请选择不超过 8 MiB 的 JSON 文件。");
    const candidate = { document_json: await file.text() };
    const agent = $("trace-import-agent").value.trim();
    if (agent) candidate.agent_id = agent;
    const run = $("trace-import-run").value.trim();
    const trial = $("trace-import-trial").value.trim();
    if (run) candidate.run_id = run;
    if (trial) candidate.trial_id = trial;
    const preview = await api("/traces/import/validate", candidate);
    $("trace-import-preview").innerHTML = "<h3>导入预览</h3>" + preview.items.map(item =>
      traceAttributes([["格式", preview.format], ["归档 Agent", item.trace.agent_id],
        ["Span / 事件", item.trace.span_count], ["文件声明 Run", item.declared.run_id],
        ["文件声明 Trial", item.declared.trial_id], ["确认关联 Trial", item.trace.trial_id], ["记录状态", item.duplicate ? "已导入" : "可导入"]])).join("");
    traceImport = candidate;
    $("trace-import-submit").hidden = false;
  }, { target: "trace-import-error" });
});

$("trace-rescore-form").addEventListener("submit", event => {
  event.preventDefault();
  action(async () => {
    const trace = projection.trace;
    let snapshot = $("trace-rescore-choice").value.trim();
    if (snapshot === "latest") {
      const created = await api("/runs/" + escId(trace.run_id) + "/trials/" + escId(trace.trial_id) + "/traces/snapshot", {});
      snapshot = created.snapshot_id;
    }
    const report = await api("/runs/" + escId(trace.run_id) + "/report");
    $("trace-rescore-dialog").close();
    openRunForm(report);
    state.runForm.traceSnapshots = { [trace.trial_id]: snapshot };
    $("run-suite").textContent += " · Trace 快照 " + short(snapshot);
  }, { target: "trace-rescore-error" });
});
for (const button of document.querySelectorAll("[data-trace-close]")) {
  button.addEventListener("click", () => button.closest("dialog").close());
}

let openHashRoute = "";
window.addEventListener("project-b-route", () => {
  if (location.hash === openHashRoute) return;
  openHashRoute = location.hash;
  const params = currentTraceParams();
  if (state.view === "trace") openTraceRoute();
  else if (state.view === "agents" && params.agent_id) {
    if (!state.busy) openAgentEditor(params.agent_id);
    else window.addEventListener("project-b-ready", () => openAgentEditor(params.agent_id), { once: true });
  } else if (state.view === "workbench" && params.run_id) {
    const load = () => action(async () => {
      await viewRun(params.run_id);
      if (params.case_id) {
        const path = "/runs/" + escId(params.run_id) + "/cases/" + escId(params.case_id);
        const [detail, explanation] = await Promise.all([api(path), api(path + "/explanation")]);
        setDetail(detail, explanation);
        const index = (detail.attempts || [detail]).findIndex(attempt => attempt.trial_id === params.trial_id);
        if (index >= 0) state.detailRepeat = index;
      }
    }, { focus: params.case_id ? "evidence-title" : "results-title", retry: true });
    if (state.busy) window.addEventListener("project-b-ready", load, { once: true });
    else load();
  }
});
