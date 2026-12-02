
"use strict";

const $ = (id) => document.getElementById(id);
const prefix = "/api/v1";
const pageSize = 15;
const labels = {
  pass: "通过", fail: "失败", unknown: "证据不足", na: "不适用",
  queued: "待执行", running: "运行中", completed: "已完成", failed: "执行失败",
  active: "已生效", candidate: "候选", archived: "已归档", inconclusive: "无法确认",
  external_http: "外部 Agent HTTP", sync_http: "同步 HTTP", async_http: "异步 HTTP",
  records: "执行记录", fixture: "Fixture", rescore: "重新评分", live: "在线", offline: "离线", mock: "模拟",
};
const views = {
  workbench: ["Agent 评测工作台", "选择测试集，执行 Agent 或导入记录，查看七维结果。"],
  agents: ["Agent 管理", "注册 HTTP Agent，查看配置并保存新版本。"],
  catalog: ["测试集管理", "编写用例与评分标准，固定版本后用于评测。"],
  history: ["运行历史", "按套题查看每次评测使用的规则与执行状态。"],
  versions: ["规则版本", "查看当前生效版本、候选规则及其验证依据。"],
};
const dimensions = {
  result: "结果", retrieval: "检索", evidence: "证据", process: "流程",
  reliability: "可靠性", efficiency: "效率", security: "权限",
};
const checkStatuses = ["pass", "fail", "unknown", "na"];
const state = {
  view: "workbench", suites: [], suite: null, cases: [], active: null, candidate: null, candidates: [],
  runs: [], history: null, versions: null, version: null, historyOffset: 0, versionOffset: 0,
  report: null, run: null, detail: null, comparison: null, busy: false,
  catalogCases: [], editor: null, runForm: null,
  agents: [], agentEditor: null, selectedAgent: null, agentVersions: new Map(),
  teaching: null, activation: null, imported: null, importVersion: null, submitRun: null,
};
let retryAction = null;

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[character]);
}

const e = escapeHtml;
const escId = encodeURIComponent;
const short = (id) => !id ? "—" : id.length > 16 ? id.slice(0, 8) + "…" + id.slice(-4) : id;
const label = (key) => Object.hasOwn(labels, key) ? labels[key] : key;
const titleFor = (id) => state.cases.find((row) => row.case_id === id)?.title || id;
const suiteKey = (suite) => `${suite.suite_id}@${suite.suite_version}`;
const query = (values) => new URLSearchParams(values);
const badge = (key, text = label(key)) =>
  `<span class="badge ${Object.hasOwn(labels, key) ? e(key) : ""}">${e(text)}</span>`;
const percent = (value) => typeof value === "number" ? `${Math.round(value * 100)}%` : "—";

const dateFormat = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
});
function timeLabel(value) {
  const date = new Date(value);
  return value && Number.isFinite(date.valueOf()) ? dateFormat.format(date) : "—";
}

class RequestError extends Error {
  constructor(message, reasons = []) {
    super(message);
    this.reasons = reasons;
  }
}

async function api(path, payload, key, method = payload === undefined ? "GET" : "POST") {
  const options = { method, signal: AbortSignal.timeout(10000) };
  if (payload !== undefined) {
    options.headers = { "Content-Type": "application/json" };
    if (key) options.headers["Idempotency-Key"] = key;
    options.body = JSON.stringify(payload);
  }
  let response;
  try {
    response = await fetch(prefix + path, options);
  } catch {
    throw new RequestError("无法连接服务。确认工作台仍在运行后重试。");
  }
  const data = await response.json().catch(() => null);
  if (!response.ok || data === null) {
    throw new RequestError(data?.error?.message || `服务返回 ${response.status}。`, data?.error?.details?.reasons || []);
  }
  return data;
}

function setNotice(text) {
  $("notice").hidden = !text;
  $("notice").textContent = text || "";
}

function showError(error, target) {
  if (target && $(target).closest("dialog")?.open) {
    $(target).hidden = false;
    $(target).textContent = [error.message, ...(error.reasons || [])].join(" ");
    return;
  }
  $("error").hidden = false;
  $("error-text").textContent = error.message;
  $("error-reasons").innerHTML = (error.reasons || []).map((reason) => `<li>${e(reason)}</li>`).join("");
  $("error-reasons").hidden = !(error.reasons || []).length;
  $("retry").hidden = !retryAction;
}

function statusConnection(status, text) {
  $("connection").dataset.state = status;
  $("connection").lastChild.textContent = text;
}

async function action(work, options = {}) {
  if (state.busy) return;
  state.busy = true;
  $("error").hidden = true;
  if (options.target) $(options.target).hidden = true;
  retryAction = options.retry ? () => action(work, options) : null;
  setNotice(options.progress);
  syncControls();
  let succeeded = false;
  try {
    await work();
    succeeded = true;
    setNotice(options.success);
    retryAction = null;
  } catch (error) {
    setNotice("");
    showError(error, options.target);
  } finally {
    state.busy = false;
    render();
    if (succeeded && options.focus && !$(options.focus).closest("[hidden]")) {
      $(options.focus).focus({ preventScroll: true });
      $(options.focus).scrollIntoView({ block: "nearest" });
    }
  }
}

function navigate(view) {
  state.view = view;
  if (location.hash !== `#${view}`) history.pushState(null, "", `#${view}`);
  renderNavigation();
}

function renderNavigation() {
  const [title, description] = views[state.view];
  $("page-title").textContent = title;
  $("page-description").textContent = description;
  $("intro-actions").hidden = state.view !== "workbench";
  $("import-open").hidden = state.view !== "workbench";
  for (const link of document.querySelectorAll("[data-view]")) {
    const selected = link.dataset.view === state.view;
    if (selected) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
    $(`view-${link.dataset.view}`).hidden = !selected;
  }
}

function syncControls() {
  const { busy, suite } = state;
  $("suite-select").disabled = busy || !state.suites.length;
  $("import-open").disabled = busy;
  $("run-active").disabled = busy || !suite || !state.cases.some((row) => row.enabled !== false);
  $("compare-submit").disabled = busy || state.runs.length < 2;
  $("retry").disabled = busy;
  for (const control of document.querySelectorAll("dialog button, dialog textarea, dialog input, dialog select")) {
    control.disabled = busy || (control.id === "import-submit" && !state.imported);
  }
  for (const control of document.querySelectorAll("[data-action]")) {
    control.disabled = busy;
  }
}

async function loadRules(preferredCandidate = state.candidate?.id) {
  const workflow = state.suite.workflow;
  const [active, list] = await Promise.all([
    api(`/rule-versions/active?${query({ workflow })}`),
    api(`/rule-versions?${query({ workflow, status: "candidate", limit: 100 })}`),
  ]);
  const candidates = list.items.filter((item) => item.parent_id === active.id);
  const selected = candidates.find((item) => item.id === preferredCandidate) || candidates[0];
  const candidate = selected ? await api(`/rule-versions/${escId(selected.id)}`) : null;
  Object.assign(state, { active, candidates, candidate });
}

async function loadHistory() {
  const filters = { offset: state.historyOffset, limit: pageSize };
  if (state.suite) filters.suite_id = state.suite.suite_id;
  if ($("history-filter").value) filters.status = $("history-filter").value;
  state.history = await api(`/runs?${query(filters)}`);
}

async function loadRuns() {
  const filters = { suite_id: state.suite.suite_id, status: "completed" };
  const [recent] = await Promise.all([listAll("/runs", filters), loadHistory()]);
  state.runs = recent;
}

async function loadVersions(chosen = state.version?.id) {
  if (!state.suite) return;
  const filters = { workflow: state.suite.workflow, offset: state.versionOffset, limit: pageSize };
  const versions = await api(`/rule-versions?${query(filters)}`);
  const selected = versions.items.find((item) => item.id === chosen) || versions.items[0];
  state.version = selected ? await api(`/rule-versions/${escId(selected.id)}`) : null;
  state.versions = versions;
}

async function selectSuite(suite, loadLatest = true) {
  Object.assign(state, { suite, cases: [], run: null, report: null, detail: null,
    active: null, candidate: null, comparison: null, candidates: [], runs: [],
    history: null, versions: null, version: null, historyOffset: 0, versionOffset: 0 });
  $("history-filter").value = "";
  $("compare-baseline").replaceChildren();
  $("compare-candidate").replaceChildren();
  const cases = await api("/suites/" + escId(suite.suite_id) + "/cases?" + query({version: suite.suite_version, limit: 100}));
  state.cases = cases.items;
  await Promise.all([loadRules(), loadRuns(), loadVersions()]);
  if (loadLatest && state.runs[0]) {
    await viewRun(state.runs[0].run_id);
    if (state.candidate && state.report?.rule_version_id === state.candidate.id) await compareCandidate();
  }
}

async function loadInitial() {
  try {
    await Promise.all([reloadCatalog(), loadAgents()]);
    if (!state.suites.length) await loadHistory();
    statusConnection("online", "本地服务已连接");
  } catch (error) {
    statusConnection("offline", "读取服务失败");
    throw error;
  }
}

function caseStatus(row) {
  if (row?.case_status) return row.case_status;
  if (!row?.checks.length) return "pending";
  return ["fail", "unknown", "pass", "na"].find((key) => row.checks.some((check) => check.status === key)) || "na";
}

const failedCheck = (detail) => detail?.checks.find((check) => check.status === "fail");
function canTeach(detail) {
  return state.report?.mode === "records" && (state.report.repeat_count || 1) === 1
    && state.report.rule_version_id === state.active?.id && !!failedCheck(detail);
}

function renderWorkflow() {
  $("workflow-scope").textContent = state.suite ? "v" + state.suite.suite_version : "等待测试集";
  const progress = state.comparison ? 4 : state.report ? 3 : state.run ? 2 : state.suite ? 1 : 0;
  Array.from($("workflow-steps").children).forEach((step, index) => {
    step.dataset.done = index < progress;
    if (index === progress) step.setAttribute("aria-current", "step");
    else step.removeAttribute("aria-current");
    step.querySelector(".step-marker").textContent = index < progress ? "✓" : index + 1;
  });
}

function renderResults() {
  const { report, run, cases, detail } = state;
  $("results-meta").textContent = run
    ? [label(run.mode), run.agent && `${run.agent.name} v${run.agent.config_version} (${label(run.agent.adapter_type)})`,
        run.rule_version_id, short(run.run_id)].filter(Boolean).join(" · ")
    : state.suite ? `${state.suite.title} · ${state.suite.case_count} 道用例` : "暂无套题";
  $("report-tools").hidden = !report;
  if (report) {
    $("report-json").href = prefix + "/runs/" + escId(report.run_id) + "/report";
    $("report-json").download = report.run_id + ".json";
    $("report-link").href = `${prefix}/runs/${escId(report.run_id)}/report?format=html`;
  }
  renderRunProgress(run);
  renderAgentEvidence(report);
  $("summary").hidden = !report;
  $("dimension-panel").hidden = !report;
  if (report) {
    $("dimension-rows").innerHTML = Object.entries(dimensions).map(([key, title]) => {
      const counts = report.summary.dimensions[key];
      return `<div><strong>${title}</strong><span>${checkStatuses
        .filter((status) => counts[status] > 0)
        .map((status) => badge(status, `${label(status)} ${counts[status]}`)).join("")}</span></div>`;
    }).join("");
    const { checks, pass_rate, decidable_coverage, case_pass_rate, execution } = report.summary;
    $("summary").innerHTML = checkStatuses.map((key) =>
      badge(key, `${label(key)} ${checks[key]}`)).join("") +
      `<span class="subtle">检查项通过率 ${percent(pass_rate)} · 可判定覆盖率 ${percent(decidable_coverage)}${execution ? " · Case 通过率 " + percent(case_pass_rate) + " · 执行失败 " + execution.failed : ""}</span>`;
  }
  const displayed = cases.length ? cases : Array.from(new Map(report?.cases.map((row) => [row.case_id, row])).values());
  $("case-rows").innerHTML = displayed.map((item) => {
    const attempts = report?.cases.filter((entry) => entry.case_id === item.case_id) || [];
    const row = attempts.find(failedCheck) || attempts.find((entry) => caseStatus(entry) === "unknown") || attempts[0];
    const check = failedCheck(row) || row?.checks.find((entry) => entry.status === "unknown");
    return `<tr class="${detail?.case_id === item.case_id ? "row-selected" : ""}">
      <td><span class="row-title">${e(item.title)}</span><code class="row-meta">${e(item.case_id)}</code></td>
      <td>${row ? badge(caseStatus(row)) : badge("na", item.enabled === false ? "已停用" : "待运行")}</td>
      <td class="row-reason">${check ? e(check.criterion) : row ? "—" : e(item.input_ref)}</td>
      <td><button class="text-button" type="button" data-action="${row ? "case" : "spec"}"
        data-id="${e(item.case_id)}">${row ? "查看七维" : "查看标准"}<span class="sr-only"> · ${e(item.title)}</span></button></td>
    </tr>`;
  }).join("") || `<tr><td class="empty-cell" colspan="4">导入套题后可查看用例和评分标准。</td></tr>`;
  $("results-note").hidden = !!report || !state.suite;
  $("results-note").textContent = run?.status === "failed"
    ? run.error?.message || "这次运行失败。"
    : "完成评测后，可查看各检查项的判定与证据。";
}

function resolveReference(row, reference) {
  if (reference.startsWith("trace:")) return row.trace?.find((event) => event.id === reference.slice(6));
  const normalized = reference.replace(/^turn:(\d+)/, "turns[$1]").replace(/^\$\.?/, "");
  const parts = Array.from(normalized.matchAll(/[A-Za-z_][\w-]*|\[(\d+|"(?:[^"\\]|\\.)*")\]/g), (part) =>
    part[1]?.startsWith('"') ? JSON.parse(part[1]) : part[1] ?? part[0]);
  return parts.reduce((value, key) => value != null && Object.hasOwn(value, key) ? value[key] : undefined, row);
}

const attemptLabel = (attempt, index) => `第 ${(attempt.repeat_index ?? index) + 1} 次`;

const traceRoles = { user: "用户", assistant: "助手", system: "系统", tool: "工具" };
const traceTypes = {
  tool_call: "工具调用", tool_result: "工具返回", message: "消息", node: "节点",
  retrieval: "检索", retry: "重试", permission: "权限检查", rule_applied: "应用规则", artifact: "产物",
};
const traceFields = {
  content: "内容", message: "消息", input: "输入", output: "输出", tool: "工具", tool_name: "工具",
  name: "名称", args: "调用参数", arguments: "调用参数", parameters: "调用参数",
  result: "返回结果", status: "状态", error: "错误",
};
const traceText = (...values) => values.find((value) => typeof value === "string" && value.trim())?.trim();
const traceLabel = (dictionary, value) => Object.hasOwn(dictionary, value) ? dictionary[value] : value;
const traceRole = (event) => traceText(event.role, event.data?.role, event.data?.message?.role);

function renderTrajectory(attempts) {
  return `<section class="trajectory" id="trajectory" aria-labelledby="trajectory-title">
    <div class="trajectory-header">
      <h3 id="trajectory-title">执行轨迹</h3>
      <div class="trajectory-controls">
        <label class="trajectory-attempt"${attempts.length === 1 ? " hidden" : ""}>执行次数
          <select id="trajectory-attempt">${attempts.map((attempt, index) =>
            `<option value="${index}">${attemptLabel(attempt, index)}</option>`).join("")}</select>
        </label>
        <div class="trajectory-views" role="group" aria-label="轨迹视图">
          <button type="button" data-trace-view="cards" aria-pressed="true" aria-controls="trajectory-cards">卡片视图</button>
          <button type="button" data-trace-view="json" aria-pressed="false" aria-controls="trajectory-json">JSON 视图</button>
        </div>
      </div>
    </div>
    <p class="trajectory-empty" id="trajectory-empty" role="status" hidden></p>
    <div class="trajectory-cards" id="trajectory-cards" hidden></div>
    <pre class="json-display trajectory-json" id="trajectory-json" tabindex="0" aria-label="轨迹 JSON" hidden></pre>
  </section>`;
}

function selectedTrace() {
  const attempts = state.detail?.attempts ?? [state.detail];
  const attempt = attempts[Number($("trajectory-attempt").value)];
  if (attempt?.observation?.trace === false || !Array.isArray(attempt?.trace)) return null;
  return attempt.trace.length || attempt.observation?.trace === true ? attempt.trace : null;
}

function trajectoryCards(trace) {
  const groups = [];
  trace.forEach((event, index) => {
    const role = traceRole(event);
    const groupTitle = traceText(event.stage, event.phase, event.data?.stage, event.data?.phase,
      event.agent, event.data?.agent) ?? (role ? traceLabel(traceRoles, role) : "执行事件");
    if (groups.at(-1)?.title !== groupTitle) groups.push({ title: groupTitle, cards: [] });
    const title = role ? traceLabel(traceRoles, role) : traceLabel(traceTypes, event.type);
    const name = traceText(event.data?.tool, event.data?.tool_name, event.data?.name);
    groups.at(-1).cards.push(`<details class="trajectory-event" data-trace-index="${index}">
      <summary><span class="trajectory-chevron" aria-hidden="true">›</span>
        <span class="trajectory-sequence">#${e(event.seq ?? index)}</span>
        <strong>${e(title)}</strong>${name ? `<code>${e(name)}</code>` : ""}
      </summary>
      <div class="trajectory-event-body"></div>
    </details>`);
  });
  return groups.map(({ title, cards }, index) => {
    const id = `trajectory-group-${index}`;
    return `<section class="trajectory-group">
      <div class="trajectory-group-heading">
        <h4><button type="button" class="trajectory-group-toggle" data-trace-action="group"
          aria-controls="${id}" aria-expanded="true"><span class="trajectory-chevron" aria-hidden="true">›</span>
          ${e(title)} <span class="trajectory-count">${cards.length} 条</span></button></h4>
        <button type="button" class="text-button trajectory-expand" data-trace-action="expand" aria-controls="${id}">
          <span class="trajectory-expand-label">全部展开</span><span class="trajectory-collapse-label">全部收起</span>
        </button>
      </div>
      <div class="trajectory-events" id="${id}">${cards.join("")}</div>
    </section>`;
  }).join("");
}

function showTrajectoryView(trace = selectedTrace()) {
  const json = $("trajectory").querySelector('[data-trace-view="json"]').getAttribute("aria-pressed") === "true";
  const empty = $("trajectory-empty");
  empty.hidden = Boolean(trace?.length);
  empty.textContent = trace === null ? "本次执行未采集轨迹。" : "已采集轨迹，共 0 条事件。";
  $("trajectory-cards").hidden = json || !trace?.length;
  const output = $("trajectory-json");
  output.hidden = !json || trace === null;
  if (!output.hidden && !output.textContent) output.textContent = JSON.stringify(trace, null, 2);
}

function updateTrajectoryAttempt() {
  const trace = selectedTrace();
  $("trajectory-cards").innerHTML = trace?.length ? trajectoryCards(trace) : "";
  $("trajectory-json").textContent = "";
  showTrajectoryView(trace);
}

function renderCheck(check, attempt, index, evaluated) {
  const refs = (check.evidence_refs ?? []).map((ref) => `
    <details class="payload-details evidence-ref" data-attempt="${index}" data-ref="${e(ref)}">
      <summary><code>${e(ref)}</code></summary><pre class="json-display"></pre>
    </details>`).join("");
  return `<li><div class="check-header"><h3>${e(check.criterion)}</h3>
    ${evaluated ? badge(check.status) : ""}
    ${check.required ? '<span class="subtle">必测</span>' : ""}
    ${evaluated && check.status === "fail" && canTeach(attempt) ? `<button class="text-button" type="button"
      data-action="teach" data-id="${e(check.check_id)}">以此补教</button>` : ""}
    </div>
    ${check.type === "judge" ? '<span class="subtle">LLM Judge' + (check.score == null ? "" : " · " + e(check.score)) + "</span>" : ""}
    ${check.reason ? `<p>${e(check.reason)}</p>` : ""}
    ${!refs && check.source ? `<p><code>${e(check.source)}</code></p>` : ""}
    ${refs}</li>`;
}

function renderEvidence() {
  const selection = state.detail;
  $("evidence-panel").hidden = !selection;
  if (!selection) return;
  const evaluated = Object.hasOwn(selection, "source_task_id");
  const attempts = selection.attempts ?? [selection];
  $("evidence-title").textContent = evaluated ? "检查与证据" : "评判标准";
  const title = selection.title ?? titleFor(selection.case_id);
  $("evidence-meta").textContent = evaluated ? `${title} · 7 个维度 · ${attempts.length} 次执行` : title;
  const headers = evaluated ? attempts.map((attempt, index) => {
    const counts = checkStatuses.map((status) => {
      const count = attempt.checks.filter((check) => check.status === status).length;
      return count ? `${label(status)} ${count}` : "";
    }).filter(Boolean).join(" · ");
    const execution = attempt.execution;
    const http = attempt.source === "external_http" && execution
      ? `<small>${e(label(execution.status))} · HTTP ${e(execution.http_status ?? "—")} · ${e(execution.http_elapsed_ms)} ms${execution.external_status ? " · " + e(execution.external_status) : ""}</small>`
      : "";
    return `<th scope="col">${attemptLabel(attempt, index)}<small>${counts}</small>${http}</th>`;
  }).join("") : "";
  const rows = Object.entries(dimensions).map(([key, name]) => {
    const groups = attempts.map((attempt) => attempt.checks.filter((check) => check.dimension === key));
    const criteria = [...new Set(groups.flat().map((check) => check.criterion))];
    const caption = criteria.length > 1 ? `${criteria.length} 项检查` : criteria[0] ?? "无检查项";
    const heading = `<span><strong>${name}</strong><small>${e(caption)}</small></span>`;
    const statuses = evaluated ? attempts.map((attempt, index) => {
      const status = attempt.dimensions?.[key] ??
        ["fail", "unknown", "pass"].find((value) => groups[index].some((check) => check.status === value)) ?? "na";
      return `<td>${badge(status)}</td>`;
    }).join("") : "";
    const id = `dimension-detail-${key}`;
    const button = `<button class="dimension-toggle" type="button" data-action="dimension"
      aria-expanded="false" aria-controls="${id}"><span class="dimension-chevron" aria-hidden="true">›</span>${heading}</button>`;
    const row = `<tr class="dimension-row"><th scope="row">${criteria.length ? button : heading}</th>${statuses}</tr>`;
    if (!criteria.length) return row;
    const details = groups.map((checks, index) => `<section class="attempt-detail">
      ${evaluated ? `<h3>${attemptLabel(attempts[index], index)}</h3>` : ""}
      ${checks.length ? `<ul class="check-list">${checks.map((check) => renderCheck(check, attempts[index], index, evaluated)).join("")}</ul>`
        : '<p class="subtle">本次无检查项。</p>'}</section>`).join("");
    return row + `<tr class="dimension-detail" id="${id}" hidden><td colspan="${evaluated ? attempts.length + 1 : 1}">
      <div class="attempt-details">${details}</div></td></tr>`;
  }).join("");

  const records = evaluated ? `<details class="payload-details record-list"><summary>执行记录 JSON</summary>${
    attempts.map((attempt, index) => `<details class="payload-details record-detail" data-attempt="${index}">
      <summary>${attemptLabel(attempt, index)} · 任务 ${e(short(attempt.source_task_id))}</summary>
      <div class="record-content"></div></details>`).join("")}</details>`
    : `<details class="payload-details record-list"><summary>用例预期 JSON</summary><pre class="json-display">${
      e(JSON.stringify({ input: selection.input, turns: selection.turns, expected: selection.expected }, null, 2))}</pre></details>`;
  const wideTable = attempts.length > 2 ? " many-attempts" : "";
  $("evidence-content").innerHTML = `<div class="table-scroll" role="region" aria-labelledby="evidence-title" tabindex="0">
    <table class="dimension-table${wideTable}" style="--attempt-count: ${attempts.length}">
    <thead><tr><th scope="col">维度与检查标准</th>${headers}</tr></thead>
    <tbody>${rows}</tbody></table></div>${evaluated ? renderTrajectory(attempts) : ""}${records}`;
  if (evaluated) updateTrajectoryAttempt();
}

$("evidence-content").addEventListener("change", ({ target }) => {
  if (target.id === "trajectory-attempt") updateTrajectoryAttempt();
});

$("evidence-content").addEventListener("click", ({ target }) => {
  const button = target.closest("button[data-trace-view], button[data-trace-action]");
  if (!button) return;
  if (button.dataset.traceView) {
    for (const option of button.parentElement.querySelectorAll("button")) {
      option.setAttribute("aria-pressed", String(option === button));
    }
    showTrajectoryView();
    return;
  }
  const events = $(button.getAttribute("aria-controls"));
  if (button.dataset.traceAction === "group") {
    events.hidden = !events.hidden;
    button.setAttribute("aria-expanded", String(!events.hidden));
    events.parentElement.querySelector(".trajectory-expand").hidden = events.hidden;
  } else {
    const cards = Array.from(events.querySelectorAll("details"));
    const open = cards.some((card) => !card.open);
    for (const card of cards) card.open = open;
  }
});

$("evidence-content").addEventListener("toggle", ({ target }) => {
  if (target.open && target.isConnected && target.matches(".trajectory-event")) {
    const body = target.querySelector(".trajectory-event-body");
    if (body.childElementCount) return;
    const event = selectedTrace()?.[Number(target.dataset.traceIndex)];
    if (!event) return;
    const entries = Object.entries(event.data ?? {});
    body.innerHTML = `<p class="trajectory-event-meta"><code>${e(event.type)}</code>
      ${event.id ? `<code>${e(event.id)}</code>` : ""}</p>
      ${entries.map(([key, value]) => `<div class="trajectory-field">
        <strong>${e(traceLabel(traceFields, key))}</strong>
        <pre class="json-display">${e(typeof value === "string" ? value : JSON.stringify(value, null, 2))}</pre>
      </div>`).join("")}`;
    return;
  }
  if (!target.open || !target.matches(".evidence-ref, .record-detail")) return;
  const attempt = state.detail?.attempts?.[Number(target.dataset.attempt)] ?? state.detail;
  if (target.matches(".evidence-ref")) {
    const output = target.querySelector("pre");
    if (!output.textContent) {
      const value = resolveReference(attempt, target.dataset.ref);
      output.textContent = value === undefined ? "该记录中没有对应值。" : JSON.stringify(value, null, 2);
    }
  } else {
    const output = target.querySelector(".record-content");
    if (output.childElementCount) return;
    const keys = ["execution", "input", "output", "turns", "trace", "artifacts", "metrics", "business_state", "observation", "evidence_issues", "judge", "error", "evaluation_error"];
    const data = Object.fromEntries(keys.map((key) => [key, attempt[key]]));
    output.innerHTML = turnEvidence(attempt) + `<pre class="json-display">${e(JSON.stringify(data, null, 2))}</pre>
      <p class="panel-note">规则 ${e(attempt.applied_rule_version_id || "—")} · 环境 ${e(attempt.environment_id)}</p>`;
  }
}, true);

function setRunOptions(id) {
  const select = $(id);
  const selected = select.value;
  select.innerHTML = '<option value="">选择运行</option>' + state.runs.map((row) =>
    `<option value="${e(row.run_id)}">v${e(row.suite_version)} · ${e(short(row.run_id))} · ${e(label(row.mode))}</option>`
  ).join("");
  if (state.runs.some((row) => row.run_id === selected)) select.value = selected;
}

function renderRules() {
  const { active, candidate, candidates, report } = state;
  $("legacy-rules").hidden = !report?.rule_version_id;
  $("comparison-empty").hidden = state.runs.length >= 2;
  $("active-rule").innerHTML = `<span>当前生效</span><strong><code>${e(active?.id || "—")}</code></strong>`;
  let content = "";
  if (active) {
    const latestRule = active.rules.at(-1)?.text;
    content += `<p class="rule-snippet">${e(latestRule || "当前版本没有补教规则。")}</p>`;
  }
  if (candidate) {
    const note = candidate.rules.at(-1)?.text;
    content += `<div class="candidate-area">
      <label for="candidate-select">待验证规则</label><select id="candidate-select">${candidates.map((item) =>
        `<option value="${e(item.id)}" ${item.id === candidate.id ? "selected" : ""}>${e(item.id)}</option>`).join("")}</select>
      <p class="candidate-note">${e(note)}</p>
      <button type="button" class="button primary full" data-action="run-candidate">导入候选记录</button>
    </div>`;
  } else if (report?.cases.some(canTeach)) {
    content += `<button type="button" class="button secondary full" data-action="teach-first">从失败项补教</button>`;
  } else if (state.suite && !report) {
    content += `<p class="candidate-note">基线运行后，可从失败检查项创建候选规则。</p>`;
  }
  $("candidate-controls").innerHTML = content;
  $("manual-compare").hidden = state.runs.length < 2;
  setRunOptions("compare-baseline");
  setRunOptions("compare-candidate");
}

function renderComparison() {
  const comparison = state.comparison;
  $("comparison-panel").hidden = !comparison;
  if (!comparison) return;
  const { result, candidate } = comparison;
  const allowed = result.gate === "pass" && candidate?.status === "candidate" && candidate.parent_id === state.active?.id;
  const title = !result.comparable ? "条件不可比" : result.gate === "pass" ? "回归通过"
    : result.gate === "fail" ? "发现回归" : "证据无法确认";
  const changes = result.changes.map((change) => `<div class="change-item">
    <strong>${e(titleFor(change.case_id))}</strong><code>${e(change.check_id)}</code>
    <div class="status-transition">${change.before ? badge(change.before) : badge("na", "未定义")} <span aria-label="变为">→</span> ${change.after ? badge(change.after) : badge("na", "未定义")}</div>
  </div>`).join("");
  const notes = result.reasons.length
    ? `<ul class="gate-reasons">${result.reasons.map((item) => `<li>${e(item)}</li>`).join("")}</ul>`
    : '<p class="subtle">两个运行的测试集和评分条件可比。</p>';
  $("comparison-content").innerHTML = `<div class="gate-header">${badge(result.gate, title)}<code>${e(candidate?.id || (result.scope === "scoring" ? "评分对比" : "运行对比"))}</code></div>
    <p class="subtle">基线 ${e(short(result.baseline_run_id))} · 候选 ${e(short(result.candidate_run_id))}</p>
    ${notes}<div class="change-list">${changes}</div>${comparisonDetails(result)}
    ${allowed ? '<button class="button primary full" type="button" data-action="activate">启用候选</button>'
      : candidate?.id === state.active?.id && result.gate === "pass" ? badge("active") : ""}`;
}

function pagination(name, result) {
  $(`${name}-prev`).disabled = state.busy || !result?.offset;
  $(`${name}-next`).disabled = state.busy || !result || result.offset + result.limit >= result.total;
  $(`${name}-page`).textContent = result?.total
    ? `${Math.floor(result.offset / result.limit) + 1} / ${Math.ceil(result.total / result.limit)}` : "—";
}

function renderHistory() {
  const result = state.history;
  $("history-count").textContent = `${state.suite?.title || "测试套题"} · ${result?.total || 0} 条`;
  $("history-rows").innerHTML = result?.items.map((run) => `<tr>
    <td><code title="${e(run.run_id)}">${e(short(run.run_id))}</code></td>
    <td><code>v${e(run.suite_version)}</code></td><td>${e(label(run.mode))}</td>
    <td>${badge(run.status)}</td><td>${e(timeLabel(run.created_at))}</td>
    <td><button class="text-button" type="button" data-action="run-detail" data-id="${e(run.run_id)}">查看运行</button></td>
  </tr>`).join("") || `<tr><td class="empty-cell" colspan="6">没有符合条件的运行。</td></tr>`;
  pagination("history", result);
}

function renderVersions() {
  const { versions, version, suite } = state;
  $("versions-scope").textContent = suite ? `${label(suite.workflow)}工作流 · ${versions?.total || 0} 个版本` : "";
  $("version-rows").innerHTML = versions?.items.map((item) => `<tr class="${item.id === version?.id ? "row-selected" : ""}">
    <td><code>${e(item.id)}</code></td><td>${badge(item.status)}</td><td><code>${e(item.parent_id || "—")}</code></td>
    <td><button class="text-button" type="button" data-action="version" data-id="${e(item.id)}">查看版本</button></td>
  </tr>`).join("") || `<tr><td class="empty-cell" colspan="4">暂无规则版本。</td></tr>`;
  pagination("versions", versions);
  $("version-detail").innerHTML = version ? `<dl class="details-list">
    <dt>版本 ID</dt><dd><code>${e(version.id)}</code></dd><dt>状态</dt><dd>${badge(version.status)}</dd>
    <dt>父版本</dt><dd><code>${e(version.parent_id || "—")}</code></dd>
    <dt>创建时间</dt><dd>${e(timeLabel(version.created_at))}</dd>
    ${version.source ? `<dt>来源检查</dt><dd><code>${e(version.source.check_id)}</code></dd>
      <dt>来源运行</dt><dd><button class="text-button" type="button" data-action="run-detail" data-id="${e(version.source.run_id)}">
        ${e(short(version.source.run_id))}</button></dd>` : ""}
    ${version.validation_run_id ? `<dt>验证运行</dt><dd><button class="text-button" type="button"
      data-action="run-detail" data-id="${e(version.validation_run_id)}">${e(short(version.validation_run_id))}</button></dd>` : ""}
  </dl><h3>规则正文</h3>${version.rules.map((rule) => `<p class="rule-text">${e(rule.text)}</p>`).join("") ||
    '<p class="rule-snippet">这个版本没有补教规则。</p>'}` : '<p class="subtle">选择一个规则版本查看详情。</p>';
}

function render() {
  renderNavigation();
  $("suite-select").innerHTML = state.suites.map((suite) =>
    `<option value="${e(suiteKey(suite))}">${e(suite.title)} · v${e(suite.suite_version)}</option>`).join("") ||
    "<option>暂无套题</option>";
  if (state.suite) $("suite-select").value = suiteKey(state.suite);
  renderWorkflow();
  renderResults();
  renderEvidence();
  renderRules();
  renderComparison();
  renderHistory();
  renderVersions();
  renderCatalog();
  renderAgents();
  syncControls();
}


async function viewRun(runId) {
  const run = await api(`/runs/${escId(runId)}`);
  if (run.suite_id !== state.suite?.suite_id || run.suite_version !== state.suite?.suite_version) {
    const suite = state.suites.find((item) => item.suite_id === run.suite_id && item.suite_version === run.suite_version);
    if (suite) await selectSuite(suite, false);
    else Object.assign(state, { suite: null, cases: [], active: null, candidate: null, comparison: null });
  }
  const report = run.status === "completed" ? await api(`/runs/${escId(runId)}/report`) : null;
  const selected = report?.cases.find(failedCheck) ?? report?.cases[0];
  const attempts = selected && report.cases.filter((entry) => entry.case_id === selected.case_id);
  const detail = attempts?.length > 1 ? { ...selected, attempts } : selected ?? null;
  Object.assign(state, { run, report, detail });
}

async function compareRuns(baselineId, candidateId) {
  const [result, run] = await Promise.all([
    api(`/comparisons?${query({ baseline_run_id: baselineId, candidate_run_id: candidateId })}`),
    api(`/runs/${escId(candidateId)}`),
  ]);
  const version = run.rule_version_id ? await api("/rule-versions/" + escId(run.rule_version_id)) : null;
  state.comparison = { result, candidate: version };
}

async function compareCandidate() {
  const { candidate, report } = state;
  if (candidate?.source && report?.rule_version_id === candidate.id) {
    await compareRuns(candidate.source.run_id, report.run_id);
  }
}

async function followRun(job) {
  const deadline = Date.now() + 120000;
  while (Date.now() < deadline) {
    const status = await api(`/runs/${escId(job.run_id)}`);
    if (["completed", "failed"].includes(status.status)) {
      await viewRun(job.run_id);
      if (state.suite) await Promise.all([loadRuns(), loadRules()]);
      if (status.status === "failed") throw new RequestError(status.error?.message || "运行执行失败。");
      await compareCandidate();
      return;
    }
    Object.assign(state, { run: status, report: null, detail: null });
    renderResults();
    renderEvidence();
    setNotice(status.agent ? "" : `评测进行中 · ${status.finished_cases} / ${status.total_cases} 次执行`);
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
  throw new RequestError("运行尚未完成。重试可继续查询同一次运行。");
}

function submissionJob(payload) {
  const key = crypto.randomUUID();
  let job = null;
  return async () => {
    job ??= await api("/runs", payload, key);
    await followRun(job);
  };
}

function showTeach(check, detail) {
  state.teaching = { parent: state.active.id, source: {
    run_id: state.report.run_id, case_id: detail.case_id, check_id: check.check_id,
  }, previous: null, key: null };
  $("teach-source").textContent = `${titleFor(detail.case_id)} / ${check.criterion}`;
  $("teach-text").value = "";
  $("teach-error").hidden = true;
  $("teach-dialog").showModal();
  $("teach-text").focus();
}

function showActivation() {
  const { result, candidate } = state.comparison;
  state.activation = { version: candidate.id, key: crypto.randomUUID(), payload: {
    baseline_run_id: result.baseline_run_id, candidate_run_id: result.candidate_run_id,
  } };
  $("activate-summary").textContent = `将 ${candidate.id} 设为当前生效版本，替换 ${state.active.id}。`;
  $("activate-error").hidden = true;
  $("activate-dialog").showModal();
  $("activate-form").querySelector(".dialog-actions [data-close]").focus();
}

function openImport(version = null) {
  Object.assign(state, { importVersion: version, imported: null, submitRun: null });
  $("import-form").reset();
  $("import-preview").hidden = true;
  $("import-error").hidden = true;
  $("import-title").textContent = version ? "导入执行记录" : "导入套题";
  $("import-file-label").textContent = version ? "选择执行记录 JSON" : "选择套题 JSON";
  $("import-suite-help").hidden = !!version;
  $("import-records-help").hidden = !version;
  $("import-submit").textContent = version ? "提交评测" : "保存套题";
  syncControls();
  $("import-dialog").showModal();
}

async function readImport() {
  const file = $("import-file").files[0];
  Object.assign(state, { imported: null, submitRun: null });
  $("import-preview").hidden = true;
  await action(async () => {
    if (!file) return;
    const version = state.importVersion;
    if (file.size > 1024 * 1024) throw new RequestError("文件超过 1 MiB。");
    let payload;
    try {
      payload = JSON.parse((await file.text()).replace(/^\uFEFF/, ""));
    } catch {
      throw new RequestError("无法读取 JSON 文件，请检查文件格式。");
    }
    if (version) {
      const suite = state.suite;
      if (!Array.isArray(payload?.records) || payload.suite_id !== suite.suite_id
          || payload.suite_version !== suite.suite_version || payload.rule_version_id !== version.id) {
        throw new RequestError("执行记录须与当前选择的套题及规则版本 " + version.id + " 一致。");
      }
      state.submitRun = submissionJob(payload);
      $("import-preview").textContent = version.id + " · " + payload.records.length + " 条执行记录";
    } else {
      if (typeof payload?.title !== "string" || !Array.isArray(payload.cases)) {
        throw new RequestError("请选择包含标题和用例列表的套题 JSON。");
      }
      $("import-preview").textContent = payload.title + " · " + payload.cases.length + " 道用例";
    }
    state.imported = payload;
    $("import-preview").hidden = false;
  }, { target: "import-error" });
}

$("suite-select").addEventListener("change", (event) => {
  const suite = state.suites.find((item) => suiteKey(item) === event.target.value);
  if (suite) action(() => selectSuite(suite), { progress: "正在读取套题…", retry: true });
});
$("run-active").addEventListener("click", () => openRunForm());
$("rescore-open").addEventListener("click", () => openRunForm(state.report));
$("import-open").addEventListener("click", () => openImport());
$("import-file").addEventListener("change", readImport);
$("retry").addEventListener("click", () => retryAction?.());

$("candidate-controls").addEventListener("change", (event) => {
  if (event.target.id !== "candidate-select") return;
  const id = event.target.value;
  action(async () => {
    state.candidate = await api(`/rule-versions/${escId(id)}`);
    state.comparison = null;
    await compareCandidate();
  });
});

$("import-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!state.imported) return;
  const payload = state.imported;
  if (state.submitRun) {
    action(async () => {
      state.comparison = null;
      await state.submitRun();
      $("import-dialog").close();
      navigate("workbench");
    }, { target: "import-error", success: "执行记录评测完成。" });
    return;
  }
  action(async () => {
    const saved = await api("/suites", payload);
    const suite = saved;
    state.suites = [suite, ...state.suites.filter((row) => suiteKey(row) !== suiteKey(suite))];
    await reloadCatalog(suite);
    $("import-dialog").close();
    navigate("workbench");
  }, { target: "import-error", success: "套题已保存。" });
});

$("teach-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const text = $("teach-text").value.trim();
  if (!text) {
    showError(new RequestError("请输入修正规则。"), "teach-error");
    $("teach-text").focus();
    return;
  }
  const draft = state.teaching;
  if (draft.previous !== text) {
    draft.previous = text;
    draft.key = crypto.randomUUID();
  }
  action(async () => {
    const candidate = await api("/rule-versions", { parent_id: draft.parent, source: draft.source, text }, draft.key);
    state.comparison = null;
    await Promise.all([loadRules(candidate.id), loadVersions(candidate.id)]);
    $("teach-dialog").close();
  }, { target: "teach-error", success: "候选已创建。运行候选后可查看回归结果。" });
});

$("activate-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const { version, key, payload } = state.activation;
  action(async () => {
    await api(`/rule-versions/${escId(version)}/activate`, payload, key);
    if (state.comparison?.candidate?.id === version) state.comparison.candidate.status = "active";
    await Promise.all([loadRules(), loadVersions(version)]);
    $("activate-dialog").close();
  }, { target: "activate-error", success: `${version} 已启用。可运行当前规则验证后续任务。` });
});

$("compare-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const baseline = $("compare-baseline").value;
  const candidate = $("compare-candidate").value;
  action(async () => {
    if (baseline === candidate) throw new RequestError("请选择两个不同的运行。");
    await compareRuns(baseline, candidate);
  }, { progress: "正在比较运行…", retry: true });
});

$("history-filter").addEventListener("change", () => {
  state.historyOffset = 0;
  action(loadHistory, { retry: true });
});

for (const [name, offset, loader] of [
  ["history", "historyOffset", loadHistory], ["versions", "versionOffset", loadVersions],
]) {
  for (const [direction, delta] of [["prev", -pageSize], ["next", pageSize]]) {
    $(`${name}-${direction}`).addEventListener("click", () => {
      state[offset] = Math.max(0, state[offset] + delta);
      action(loader, { retry: true });
    });
  }
}

document.addEventListener("click", (event) => {
  const target = event.target.closest("[data-close], [data-action], [data-view]");
  if (!target) return;
  if (target.dataset.close) {
    $(target.dataset.close).close();
    return;
  }
  if (target.dataset.view) {
    event.preventDefault();
    navigate(target.dataset.view);
    return;
  }
  if (state.busy) return;
  const { action: kind, id } = target.dataset;
  if (kind === "dimension") {
    const details = $(target.getAttribute("aria-controls"));
    details.hidden = !details.hidden;
    target.setAttribute("aria-expanded", String(!details.hidden));
    return;
  }
  if (["create-suite", "edit-suite", "version-suite", "delete-suite", "suite-history", "open-suite",
       "create-case", "edit-case", "version-case", "detail-case"].includes(kind)) {
    handleCatalog(kind, id);
    return;
  }
  if (kind === "create-agent" || kind === "edit-agent") {
    openAgentEditor(id);
    return;
  }
  if (kind === "run-candidate") openImport(state.candidate);
  if (kind === "activate") showActivation();
  if (kind === "teach") showTeach(state.detail.checks.find((check) => check.check_id === id), state.detail);
  if (kind === "teach-first") {
    const detail = state.report.cases.find(canTeach);
    showTeach(failedCheck(detail), detail);
  }
  if (kind === "version") action(async () => {
    state.version = await api(`/rule-versions/${escId(id)}`);
  });
  if (kind === "run-detail") action(async () => {
    await viewRun(id);
    state.comparison = null;
    await compareCandidate();
    navigate("workbench");
  }, { progress: "正在读取运行…", retry: true });
  if (kind === "case" || kind === "spec") {
    const suite = state.suite;
    const path = kind === "case" ? `/runs/${escId(state.report.run_id)}/cases/${escId(id)}`
      : `/suites/${escId(suite.suite_id)}/versions/${escId(suite.suite_version)}/cases/${escId(id)}/spec`;
    action(async () => {
      state.detail = await api(path);
    }, { retry: true, focus: "evidence-title" });
  }
});


async function listAll(path, filters = {}) {
  const rows = [];
  const limit = 100;
  while (true) {
    const page = await api(path + "?" + query({ ...filters, offset: rows.length, limit }));
    rows.push(...page.items);
    if (!page.items.length || rows.length >= page.total) return rows;
  }
}

async function reloadCatalog(preferred = state.suite) {
  const [suites, cases] = await Promise.all([listAll("/suites"), listAll("/cases")]);
  state.suites = suites;
  state.catalogCases = cases;
  const selected = state.suites.find((suite) => preferred && suiteKey(suite) === suiteKey(preferred)) || state.suites[0];
  if (selected) await selectSuite(selected);
  else Object.assign(state, { suite: null, cases: [], run: null, report: null, detail: null,
    runs: [], active: null, versions: null, version: null, comparison: null });
}

function catalogButton(kind, id, label) {
  return '<button class="text-button" type="button" data-action="' + kind + '" data-id="' +
    e(id) + '">' + label + "</button>";
}

function renderCatalog() {
  const suiteRows = state.suites.map((suite) => {
    const id = suiteKey(suite);
    return "<tr><td><strong>" + e(suite.title) + '</strong><code class="row-meta">' + e(suite.suite_id) +
      '</code></td><td>v' + e(suite.suite_version) + "</td><td>" + e(suite.case_count) +
      '</td><td><div class="toolbar">' + catalogButton("open-suite", id, "查看用例") + catalogButton("suite-history", id, "使用历史") +
      catalogButton("edit-suite", id, "编辑") + catalogButton("version-suite", id, "新版本") +
      catalogButton("delete-suite", id, "删除") + "</div></td></tr>";
  });
  const caseRows = state.catalogCases.map(({ definition: item, frozen }) =>
    "<tr><td><strong>" + e(item.title) + '</strong><code class="row-meta">' + e(item.case_id) +
    "</code></td><td>v" + e(item.case_version) + "</td><td>" + (frozen ? "已冻结" : "草稿") +
    '</td><td><div class="toolbar">' + catalogButton("detail-case", item.case_id, "查看标准") +
    catalogButton(frozen ? "version-case" : "edit-case", item.case_id, frozen ? "新版本" : "编辑") +
    "</div></td></tr>");
  $("catalog-suites").innerHTML = suiteRows.join("") || '<tr><td colspan="4" class="empty-cell">创建或导入测试集。</td></tr>';
  $("catalog-cases").innerHTML = caseRows.join("") || '<tr><td colspan="4" class="empty-cell">创建用例后，可按 ID 添加到测试集。</td></tr>';
}

function showCatalog({ path, method = "POST", title, help, value, readOnly = false }) {
  state.editor = { path, method };
  $("catalog-title").textContent = title;
  $("catalog-help").textContent = help;
  $("catalog-editor").hidden = method === "DELETE";
  $("catalog-json").readOnly = readOnly;
  $("catalog-json").value = value === undefined ? "" : JSON.stringify(value, null, 2);
  $("catalog-save").hidden = readOnly;
  $("catalog-save").textContent = method === "DELETE" ? "删除版本" : "保存";
  $("catalog-error").hidden = true;
  $("catalog-dialog").showModal();
}

function handleCatalog(kind, id) {
  if (kind === "create-suite") {
    showCatalog({ path: "/suites", title: "创建测试集", help: "case_ids 填写用例库 ID。也可先保存空测试集。",
      value: { suite_id: "", name: "", description: "", domain: "", case_ids: [] } });
    return;
  }
  if (kind === "create-case") {
    showCatalog({ path: "/cases", title: "创建用例", help: "用 expected 和 checks 填写评分标准。多轮输入使用 turns。",
      value: { case_id: "", title: "", input: { message: "" }, expected: {},
        checks: [{ check_id: "has-answer", dimension: "result", type: "exists", source: "output.answer", required: true }] } });
    return;
  }
  if (kind.endsWith("-case")) {
    action(async () => {
      const path = "/cases/" + escId(id);
      const item = await api(path);
      if (kind === "detail-case") {
        showCatalog({ path, method: "GET", title: "用例与评分标准", help: item.frozen ? "已冻结的用例版本。" : "草稿用例。",
          value: item.definition, readOnly: true });
      } else if (kind === "version-case") {
        const version = String(Number(item.definition.case_version) + 1);
        showCatalog({ path: "/cases", title: "创建用例版本", help: "保存后可在测试集新版本中引用此用例。",
          value: { ...item.definition, case_version: version } });
      } else {
        showCatalog({ path, method: "PUT", title: "编辑用例", help: "修改输入、轮次或评分标准。",
          value: item.definition });
      }
    });
    return;
  }
  const suite = state.suites.find((item) => suiteKey(item) === id);
  if (!suite) return;
  if (kind === "suite-history" || kind === "open-suite") {
    action(async () => {
      await selectSuite(suite, kind === "suite-history");
      navigate(kind === "open-suite" ? "workbench" : "history");
    });
    return;
  }
  const path = "/suites/" + escId(suite.suite_id);
  if (kind === "delete-suite") {
    showCatalog({ path: path + "?" + query({ version: suite.suite_version }), method: "DELETE", title: "删除测试集版本",
      help: "删除 " + suite.title + " v" + suite.suite_version + "。已被运行引用的版本无法删除。" });
    return;
  }
  action(async () => {
    const detail = await api(path + "?" + query({ version: suite.suite_version }));
    const versions = detail.versions;
    const editing = kind === "edit-suite";
    const frozen = editing && detail.run_count > 0;
    const latest = versions.reduce((largest, item) => Math.max(largest, Number(item.suite_version)), 0);
    showCatalog({ path: path + (editing ? "" : "/versions"), method: editing ? "PUT" : "POST",
      title: frozen ? "测试集版本详情" : editing ? "编辑测试集版本" : "创建测试集版本",
      help: frozen ? "已被运行引用。可创建新版本继续编辑。" : "可填写 case_ids 引用用例库，或填写 cases 保存内嵌定义。",
      value: frozen ? detail : { version: editing ? suite.suite_version : String(latest + 1),
        ...(!editing ? { base_version: suite.suite_version } : {}),
        name: detail.name, description: detail.description, domain: detail.domain },
      readOnly: frozen });
  });
}

$("catalog-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const editor = state.editor;
  if (!editor || editor.method === "GET" || $("catalog-json").readOnly) return;
  action(async () => {
    let payload;
    if (editor.method !== "DELETE") {
      try { payload = JSON.parse($("catalog-json").value); }
      catch { throw new RequestError("请输入合法 JSON。"); }
    }
    const saved = await api(editor.path, payload, undefined, editor.method);
    await reloadCatalog(saved.suite_version ? saved : state.suite);
    $("catalog-dialog").close();
  }, { target: "catalog-error", success: editor.method === "DELETE" ? "测试集版本已删除。" : "定义已保存。" });
});

function turnEvidence(detail) {
  if (!detail.turns?.length || !Object.hasOwn(detail, "source_task_id")) return "";
  return '<details class="payload-details"><summary>多轮输入与输出</summary>' + detail.turns.map((turn) =>
    '<div class="turn-row"><strong>第 ' + (turn.turn_index + 1) + ' 轮</strong><pre class="json-display">' +
    e(JSON.stringify({ input: turn.input, output: turn.output, elapsed_ms: turn.elapsed_ms }, null, 2)) + "</pre></div>"
  ).join("") + "</details>";
}

function comparisonDetails(result) {
  const keys = ["case_changes", "dimension_changes", "metrics", "judge_totals", "new_failures",
    "fixed_failures", "evidence_gaps"];
  const titles = ["Case 变化", "维度变化", "耗时、Token 和费用", "裁判开销", "新增失败", "已修复失败", "证据缺失"];
  return keys.map((key, index) => {
    const value = result[key];
    if (!value || Array.isArray(value) && !value.length) return "";
    return '<details class="payload-details compare-data"><summary>' + titles[index] +
      '</summary><pre class="json-display">' + e(JSON.stringify(value, null, 2)) + "</pre></details>";
  }).join("");
}

async function loadAgents() {
  state.agents = await listAll("/agents");
  state.agentVersions.clear();
}

async function agentDetail(id) {
  if (!state.agentVersions.has(id)) {
    state.agentVersions.set(id, await api("/agents/" + escId(id)));
  }
  return state.agentVersions.get(id);
}

function agentConfig(id, version) {
  return api(`/agents/${escId(id)}/versions/${escId(version)}`);
}

function renderAgents() {
  $("agent-rows").innerHTML = state.agents.map((agent) => `<tr>
    <td><strong>${e(agent.name)}</strong><code class="row-meta">${e(agent.agent_id)}</code></td>
    <td>${e(label(agent.adapter_type))}</td><td>v${e(agent.latest_version)}</td>
    <td>${catalogButton("edit-agent", agent.agent_id, "配置与版本")}</td></tr>`).join("")
    || '<tr><td class="empty-cell" colspan="4">暂无已注册 Agent。</td></tr>';
}

function openAgentEditor(id) {
  action(async () => {
    const current = id ? await agentDetail(id) : null;
    const value = current ? await agentConfig(id, current.latest_version) : {
      agent_id: "local-agent", name: "本地 Agent", adapter_type: "sync_http",
      base_url: "http://127.0.0.1:8787", session_mode: "stateless",
      request: { path: "/api/chat", input_mapping: { message: "turn.input.message" } },
      response: { output_path: "$.data" },
    };
    state.agentEditor = { id, key: null, digest: null };
    $("agent-title").textContent = current ? current.name : "注册 Agent";
    $("agent-version-field").hidden = !current;
    $("agent-use").hidden = !current;
    $("agent-version").innerHTML = (current?.versions || []).map(({ config_version }) =>
      `<option value="${e(config_version)}">v${e(config_version)}</option>`).join("");
    $("agent-json").value = JSON.stringify(value, null, 2);
    $("agent-save").textContent = current ? "保存为新版本" : "注册";
    $("agent-error").hidden = true;
    $("agent-dialog").showModal();
  }, { retry: true });
}

$("agent-version").addEventListener("change", () => {
  const { id } = state.agentEditor;
  const version = $("agent-version").value;
  action(async () => {
    $("agent-json").value = JSON.stringify(await agentConfig(id, version), null, 2);
  }, { target: "agent-error", retry: true });
});

$("agent-use").addEventListener("click", () => {
  state.selectedAgent = { id: state.agentEditor.id, version: $("agent-version").value };
  $("agent-dialog").close();
  navigate("workbench");
  if (state.suite) openRunForm(null, "external_http");
  else setNotice("已选择 Agent。导入或选择测试集后即可发起评测。");
});

$("agent-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const editor = state.agentEditor;
  action(async () => {
    let config;
    try { config = JSON.parse($("agent-json").value); }
    catch { throw new RequestError("请输入合法的 Agent 配置 JSON。"); }
    if (!config || Array.isArray(config) || typeof config !== "object") {
      throw new RequestError("Agent 配置必须是 JSON 对象。");
    }
    if (editor.id) delete config.config_version;
    const digest = JSON.stringify(config);
    if (editor.digest !== digest) {
      editor.digest = digest;
      editor.key = crypto.randomUUID();
    }
    const result = await api(editor.id ? `/agents/${escId(editor.id)}/versions` : "/agents", config, editor.key);
    await loadAgents();
    state.selectedAgent = { id: result.agent_id, version: result.latest_version };
    $("agent-dialog").close();
  }, { target: "agent-error", success: "Agent 配置已保存。" });
});

function renderRunProgress(run) {
  const element = $("run-progress");
  element.hidden = !run?.agent || !["running", "queued"].includes(run.status);
  if (element.hidden) return;
  const current = run.current_case_id
    ? ` · ${run.current_case_id} · 第 ${run.current_repeat_index + 1} 次` : "";
  element.textContent = `${run.run_id} · ${run.agent.name} · ${label(run.status)} · ${run.total_suite_cases} 道用例 · ${run.finished_cases} / ${run.total_cases} 次执行${current}`;
}

function renderAgentEvidence(report) {
  $("agent-evidence").hidden = !report?.agent;
  if (!report?.agent) return;
  const { unobservable_attempts: gaps, total_attempts: total, execution, http_elapsed_ms: http } = report.summary;
  const evidence = { input_output: "输入输出", trace: "Trace", token_usage: "Token",
    business_state: "业务状态", artifacts: "产物", cost: "成本" };
  const rows = Object.entries(evidence).filter(([key]) => Object.hasOwn(gaps, key)).map(([key, title]) =>
    `<div><strong>${title}</strong><span>${total - gaps[key]} / ${total} 次有证据</span></div>`);
  if (http) rows.unshift(`<div><strong>HTTP 总耗时</strong><span>${e(http.total ?? "—")} ms</span></div>`);
  rows.unshift(`<div><strong>外部执行</strong><span>完成 ${execution.completed} · 失败 ${execution.failed}</span></div>`);
  $("agent-evidence-rows").innerHTML = rows.join("");
}

function syncSuiteVersions(preferred) {
  const id = $("run-suite-id").value;
  const versions = state.suites.filter((suite) => suite.suite_id === id);
  $("run-suite-version").innerHTML = versions.map((suite) =>
    `<option value="${e(suite.suite_version)}">v${e(suite.suite_version)}</option>`).join("");
  if (versions.some((suite) => suite.suite_version === preferred)) $("run-suite-version").value = preferred;
}

async function syncAgentVersions(preferred) {
  const id = $("run-agent").value;
  const agent = id ? await agentDetail(id) : null;
  if ($("run-agent").value !== id) return;
  $("run-agent-version").innerHTML = (agent?.versions ?? []).map(({ config_version }) =>
    `<option value="${e(config_version)}">v${e(config_version)}</option>`).join("");
  if (agent?.versions.some((item) => item.config_version === preferred)) $("run-agent-version").value = preferred;
}

function syncRunInputs() {
  const normal = !state.runForm.report;
  const external = normal && $("run-mode").value === "external_http";
  $("run-external").hidden = !external;
  $("run-file-fields").hidden = external;
  $("run-suite").hidden = external;
  $("run-file").required = normal && !external;
  for (const id of ["run-agent", "run-agent-version", "run-suite-id", "run-suite-version"]) {
    $(id).required = external;
  }
}

$("run-agent").addEventListener("change", () => {
  $("run-agent-version").replaceChildren();
  action(() => syncAgentVersions(), { target: "run-error" });
});
$("run-suite-id").addEventListener("change", () => syncSuiteVersions());
$("run-mode").addEventListener("change", () => {
  syncRunInputs();
  if ($("run-mode").value === "external_http") {
    action(() => syncAgentVersions(state.selectedAgent?.version), { target: "run-error" });
  }
});

function syncJudgeOptions() {
  const enabled = $("run-judge").checked;
  $("run-model-field").hidden = !enabled;
  $("run-judge-help").hidden = !enabled;
}

function openRunForm(report = null, mode = "records") {
  state.runForm = { report, suite: state.suite, key: null, digest: null };
  $("run-form").reset();
  $("run-inputs").hidden = !!report;
  $("run-mode").value = mode;
  const suites = Array.from(new Map(state.suites.map((suite) => [suite.suite_id, suite.title])));
  $("run-suite-id").innerHTML = suites.map(([id, title]) =>
    `<option value="${e(id)}">${e(title)}</option>`).join("");
  if (state.suite) $("run-suite-id").value = state.suite.suite_id;
  syncSuiteVersions(state.suite?.suite_version);
  $("run-agent").innerHTML = state.agents.map((agent) =>
    `<option value="${e(agent.agent_id)}">${e(agent.name)} (${e(label(agent.adapter_type))})</option>`).join("")
    || '<option value="">请先注册 Agent</option>';
  if (state.agents.some((agent) => agent.agent_id === state.selectedAgent?.id)) {
    $("run-agent").value = state.selectedAgent.id;
  }
  $("run-agent-version").replaceChildren();
  syncRunInputs();
  $("run-scoring-field").hidden = !report;
  $("run-error").hidden = true;
  $("run-title").textContent = report ? "重新评分" : "开始评测";
  $("run-submit").textContent = report ? "重新评分" : "开始评测";
  $("run-suite").textContent = report ? "来源运行 " + short(report.run_id)
    : state.suite.title + " v" + state.suite.suite_version;
  syncJudgeOptions();
  $("run-dialog").showModal();
  if (mode === "external_http") action(() => syncAgentVersions(state.selectedAgent?.version), { target: "run-error" });
}

$("run-judge").addEventListener("change", syncJudgeOptions);
$("run-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const context = state.runForm;
  let job;
  action(async () => {
    if (job) return followRun(job);
    const judge = $("run-judge").checked;
    const model = $("run-model").value.trim();
    const payload = { judge_profile: judge ? "llm" : "off" };
    if (judge && model) payload.judge_model = model;
    let path = "/runs";
    if (context.report) {
      path += "/" + escId(context.report.run_id) + "/rescore";
      const value = $("run-scoring").value.trim();
      if (value) {
        try { payload.scoring = JSON.parse(value); }
        catch { throw new RequestError("评分标准改动必须为合法 JSON。"); }
      }
    } else if ($("run-mode").value === "external_http") {
      Object.assign(payload, { mode: "external_http", agent_id: $("run-agent").value,
        agent_config_version: $("run-agent-version").value, suite_id: $("run-suite-id").value,
        suite_version: $("run-suite-version").value, repeat_count: Number($("run-repeat").value) });
    } else {
      const file = $("run-file").files[0];
      if (!file || file.size > 1024 * 1024) throw new RequestError("请选择不超过 1 MiB 的 JSON 文件。");
      let parsed;
      try { parsed = JSON.parse((await file.text()).replace(/^\uFEFF/, "")); }
      catch { throw new RequestError("无法读取执行数据 JSON。"); }
      const mode = $("run-mode").value;
      const field = mode === "fixture" ? "fixtures" : "records";
      const rows = Array.isArray(parsed) ? parsed : parsed?.[field];
      if (!Array.isArray(rows)) throw new RequestError("文件须包含 " + field + " 数组。");
      if (!Array.isArray(parsed)) {
        if (Object.hasOwn(parsed, "suite_id") && parsed.suite_id !== context.suite.suite_id
            || Object.hasOwn(parsed, "suite_version") && parsed.suite_version !== context.suite.suite_version) {
          throw new RequestError("文件中的测试集或版本与所选版本不一致。");
        }
        if (mode === "records" && parsed.rule_version_id != null) payload.rule_version_id = parsed.rule_version_id;
      }
      Object.assign(payload, { suite_id: context.suite.suite_id, suite_version: context.suite.suite_version,
        mode, repeat_count: Number($("run-repeat").value), [field]: rows });
    }
    const digest = JSON.stringify(payload);
    if (context.digest !== digest) {
      context.digest = digest;
      context.key = crypto.randomUUID();
    }
    job = await api(path, payload, context.key);
    if (payload.mode === "external_http") state.selectedAgent = { id: payload.agent_id, version: payload.agent_config_version };
    $("run-dialog").close();
    state.comparison = null;
    navigate("workbench");
    await followRun(job);
  }, { target: "run-error", retry: true });
});

function fromHash() {
  const view = location.hash.slice(1);
  if (Object.hasOwn(views, view)) state.view = view;
  else if (!view) state.view = "workbench";
  renderNavigation();
}

for (const dialog of document.querySelectorAll("dialog")) {
  dialog.addEventListener("cancel", (event) => {
    if (state.busy) event.preventDefault();
  });
}
window.addEventListener("hashchange", fromHash);
window.addEventListener("popstate", fromHash);
fromHash();
action(loadInitial, { retry: true });
