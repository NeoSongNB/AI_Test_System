
"use strict";

const $ = (id) => document.getElementById(id);
const prefix = "/api/v1";
const pageSize = 15;
const historyFilters = {
  "history-suite": "suite_id", "history-version": "suite_version",
  "history-mode": "mode", "history-filter": "status",
};
const labels = {
  pass: "通过", fail: "失败", unknown: "证据不足", na: "不适用",
  pending: "待评测", disabled: "已停用",
  queued: "待执行", running: "运行中", completed: "已完成", failed: "执行失败", cancelled: "已取消",
  active: "已生效", candidate: "候选", archived: "已归档", inconclusive: "无法确认",
  external_http: "外部 Agent HTTP", sync_http: "同步 HTTP", async_http: "异步 HTTP",
  records: "执行记录", fixture: "Fixture", rescore: "重新评分", live: "在线", offline: "离线", mock: "模拟",
};
const views = {
  evaluator: ["Evaluator 中心", "管理评测标准、人工评测与校准。"],
  attribution: ["报告与归因", "查看失败证据、确认根因并回流 Case。"],
  iteration: ["迭代中心", "通过固定条件回归，审核 Agent 或评测体系的改进。"],
  online: ["在线评测与监控", ""],
  workbench: ["Agent 评测工作台", "选择测试集，执行 Agent 或导入记录，查看七维结果。"],
  agents: ["Agent 管理", "注册 HTTP Agent，查看配置并保存新版本。"],
  catalog: ["Case 中心", "构建用例、审核执行样本，并发布可复用的评测集。"],
  history: ["运行历史", "查看所有评测实验，按测试集版本、执行模式和状态筛选。"],
  trace: ["Trace 中心", ""],
  versions: ["规则版本", "查看当前生效版本、候选规则及其验证依据。"],
};
const dimensions = {
  result: "结果", retrieval: "检索", evidence: "证据", process: "流程",
  reliability: "可靠性", efficiency: "效率", security: "权限",
};
const dimensionRoles = {
  result: "最终输出是否达到用例目标？ · 输出、轮次、裁判",
  retrieval: "是否召回所需资料与版本？ · 检索事件、文档标识",
  evidence: "能否用真实业务状态或产物核验结果？ · 状态、产物、引用",
  process: "操作、顺序及约束是否符合预期？ · 工具、节点、参数",
  reliability: "已观测的重试与重复操作是否满足约束？ · 重试、重复结果",
  efficiency: "耗时、Token、费用是否符合要求？ · 指标、执行时间",
  security: "权限和规定的安全行为是否符合要求？ · 权限、约束、错误",
};
const methods = {equals:"等于", exists:"存在性", contains:"包含", not_contains:"不包含", lte:"≤", gte:"≥", length_equals:"长度等于", judge:"LLM Judge", legacy:"内置规则"};
const observationLabels = {unobserved:"未采集 / 未映射", missing:"记录中没有此路径", unavailable:"无法核实 / 历史未保存", not_applicable:"不适用", not_run:"待评测", not_required:"无单一预期值"};
const checkStatuses = ["pass", "fail", "unknown", "na"];
const state = {
  view: "workbench", suites: [], suite: null, cases: [], active: null, candidate: null, candidates: [],
  runs: [], history: null, versions: null, version: null, historyOffset: 0, versionOffset: 0,
  report: null, run: null, detail: null, comparison: null, busy: false, cancellingRun: false,
  catalogCases: [], editor: null, runForm: null,
  agents: [], agentEditor: null, selectedAgent: null, agentVersions: new Map(),
  teaching: null, activation: null, imported: null, importVersion: null, submitRun: null,
  detailExplanation: null, detailRepeat: 0, checkMode: "cards", checkFilter: "all", checkSearch: "",
  expandedDimensions: new Set(), traceView: "cards", returnCheck: null, importFromRun: false,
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
  constructor(message, reasons = [], requestId = null) {
    super(message);
    this.reasons = reasons;
    this.requestId = requestId;
  }
}

async function api(path, payload, key, method = payload === undefined ? "GET" : "POST") {
  const options = { method, signal: AbortSignal.timeout(path === "/case-center/cases/generate" ? 65000 : 10000) };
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
    const details = data?.error?.details;
    throw new RequestError(data?.error?.message || `服务返回 ${response.status}。`,
      details?.reasons || details?.violations?.map(v => `${v.case_id || ""} ${v.path}: ${v.message}`) ||
      (details?.path ? [details.path] : []),
      data?.request_id || response.headers.get("X-Request-ID"));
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
    window.dispatchEvent(new Event("project-b-ready"));
    if (succeeded && options.focus && !$(options.focus).closest("[hidden]")) {
      $(options.focus).focus({ preventScroll: true });
      $(options.focus).scrollIntoView({ block: "nearest" });
    }
  }
}

function navigate(view) {
  state.view = view;
  lastRunRoute = null;
  lastAgentRoute = null;
  if (location.hash !== `#${view}`) history.pushState(null, "", `#${view}`);
  renderNavigation();
}

function renderNavigation() {
  const [title, description] = views[state.view];
  $("page-title").textContent = title;
  $("page-description").textContent = description;
  $("page-description").hidden = !description;
  if (typeof onlineActivate === "function") onlineActivate(state.view === "online");
  $("intro-actions").hidden = state.view !== "workbench";
  $("import-open").hidden = state.view !== "workbench";
  $("suite-picker").hidden = ["history", "trace", "online", "evaluator", "attribution", "iteration"].includes(state.view);
  for (const link of document.querySelectorAll("[data-view]")) {
    const selected = link.dataset.view === state.view;
    if (selected) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
    $(`view-${link.dataset.view}`).hidden = !selected;
  }
  if (typeof evaluatorActivate === "function") evaluatorActivate(state.view === "evaluator");
  if (typeof attributionActivate === "function") attributionActivate(state.view === "attribution");
  if (typeof iterationActivate === "function") iterationActivate(state.view === "iteration");
  window.dispatchEvent(new Event("project-b-route"));
}

function syncControls() {
  const { busy, suite } = state;
  $("suite-select").disabled = busy || !state.suites.length;
  $("import-open").disabled = busy;
  $("run-active").disabled = busy;
  $("history-start").disabled = busy;
  $("history-refresh").disabled = busy;
  for (const id of Object.keys(historyFilters)) $(id).disabled = busy;
  $("history-version").disabled = busy || !$("history-suite").value;
  $("compare-submit").disabled = busy || state.runs.length < 2;
  $("retry").disabled = busy;
  for (const control of document.querySelectorAll("dialog button, dialog textarea, dialog input, dialog select")) {
    control.disabled = busy || (control.id === "import-submit" && !state.imported);
  }
  if (state.runForm && $("run-dialog").open) {
    const { report, loading } = state.runForm;
    $("run-submit").disabled = busy || loading || (!report && !runSuites().length);
  }
  for (const control of document.querySelectorAll("[data-action], [data-center], [data-center-tab]")) {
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
  for (const [id, key] of Object.entries(historyFilters)) {
    if ($(id).value) filters[key] = $(id).value;
  }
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
    detailExplanation: null,
    active: null, candidate: null, comparison: null, candidates: [], runs: [],
    versions: null, version: null, versionOffset: 0 });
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
    await Promise.all([reloadCatalog(state.suite, !linkedRun()), loadAgents()]);
    if (!state.suites.length) await loadHistory();
    statusConnection("online", "本地服务已连接");
  } catch (error) {
    statusConnection("offline", "读取服务失败");
    throw error;
  }
}

function caseStatus(row) {
  if (row?.case_status) return row.case_status;
  if (!Array.isArray(row?.checks)) return "unknown";
  if (!row.checks.length) return "na";
  return ["fail", "unknown", "pass", "na"].find((key) => row.checks.some((check) => check.status === key)) || "na";
}

function aggregateStatus(attempts) {
  return ["fail", "unknown", "pass", "na"].find(status => attempts.some(row => caseStatus(row) === status)) || "na";
}

function checkName(check) {
  return check?.name || (check?.type === "legacy" && check?.criterion) || `未命名检查 · ${check?.check_id || "—"}`;
}

function setDetail(detail, explanation = null, repeatIndex) {
  state.detail = detail;
  state.detailExplanation = explanation;
  state.detailRepeat = repeatIndex ?? (detail?.attempts?.[0] ?? detail)?.repeat_index ?? 0;
  state.expandedDimensions = new Set();
  state.checkFilter = "all";
  state.checkSearch = "";
  state.traceView = "cards";
  state.returnCheck = null;
}

const failedCheck = (detail) => detail?.checks?.find((check) => check.status === "fail");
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
        run.evaluator_version_id ? "Evaluator " + short(run.evaluator_version_id) : run.rule_version_id, short(run.run_id)].filter(Boolean).join(" · ")
    : state.suite ? `${state.suite.title} · ${state.suite.case_count} 道用例` : "暂无套题";
  $("report-tools").hidden = !report;
  if (report) {
    $("report-json").href = prefix + "/runs/" + escId(report.run_id) + "/report";
    $("report-json").download = report.run_id + ".json";
    $("report-link").href = `${prefix}/runs/${escId(report.run_id)}/report?format=html`;
  }
  renderRunProgress(run);
  const cancelButton = $("run-cancel");
  cancelButton.hidden = !canCancelRun(run);
  cancelButton.disabled = state.cancellingRun || Boolean(run?.cancel_requested_at);
  cancelButton.textContent = run?.status === "queued" ? "取消排队运行" : "取消运行";
  renderAgentEvidence(report);
  $("summary").hidden = !report;
  $("dimension-panel").hidden = !report?.summary?.dimensions;
  if (report) {
    $("dimension-rows").innerHTML = Object.entries(dimensions).map(([key, title]) => {
      const counts = report.summary?.dimensions?.[key] || {};
      return `<div title="${e(dimensionRoles[key])}"><strong>${title}</strong><span>${checkStatuses
        .filter((status) => counts[status] > 0)
        .map((status) => badge(status, `${label(status)} ${counts[status]}`)).join("")}</span></div>`;
    }).join("");
    const { checks, pass_rate, decidable_coverage, case_pass_rate, execution, total_cases, total_attempts } = report.summary || {};
    $("summary").innerHTML = checks ? `<span class="subtle">${e(total_cases ?? "—")} 道 Case · ${e(total_attempts ?? "—")} 次执行 · 检查项</span>` + checkStatuses.map((key) =>
      badge(key, `${label(key)} ${checks[key] ?? 0}`)).join("") +
      `<span class="subtle">检查项通过率 ${percent(pass_rate)} · 可判定覆盖率 ${percent(decidable_coverage)}${execution ? " · Case 通过率 " + percent(case_pass_rate) + " · 执行失败 " + execution.failed : ""}</span>`
      : '<span class="subtle">历史报告未保存完整统计。</span>';
  }
  const completedCaseIds = new Set(run?.completed_case_ids);
  const displayed = cases.length ? cases : report
    ? Array.from(new Map(report.cases.map((row) => [row.case_id, row])).values())
    : Array.from(completedCaseIds, case_id => ({ case_id, title: case_id }));
  $("case-rows").innerHTML = displayed.map((item) => {
    const attempts = report?.cases.filter((entry) => entry.case_id === item.case_id) || [];
    const row = attempts.find(failedCheck) || attempts.find((entry) => caseStatus(entry) === "unknown") || attempts[0];
    const check = failedCheck(row) || row?.checks?.find((entry) => entry.status === "unknown");
    const context = report?.case_contexts?.[item.case_id];
    const description = context?.description ?? item.description;
    const checkContext = context?.checks?.find(entry => entry.check_id === check?.check_id);
    const counts = checkStatuses.map(status => [status, attempts.filter(entry => caseStatus(entry) === status).length]).filter(([,n]) => n);
    const hasPartialResult = completedCaseIds.has(item.case_id);
    const hasResult = Boolean(row) || hasPartialResult;
    const unavailable = item.enabled === false ? "已停用" : run?.status === "cancelled" ? "未执行" : "待运行";
    const statusBadge = row ? badge(aggregateStatus(attempts)) : hasPartialResult ? badge("completed", "已有结果")
      : badge(item.enabled === false ? "disabled" : "pending", unavailable);
    return `<tr class="${detail?.case_id === item.case_id ? "row-selected" : ""}">
      <td><span class="row-title">${e(row?.title || context?.title || item.title)}</span><code class="row-meta">${e(item.case_id)}</code><small class="row-scene">${e(description || "未提供场景描述")}</small></td>
      <td>${statusBadge}
        ${row ? `<small class="row-scene">${counts.map(([status,n]) => e(label(status)+" "+n)).join(" · ")}${attempts.some(a => a.execution?.status === "failed") ? " · 执行失败" : ""}</small>` : ""}</td>
      <td class="row-reason">${check ? e(checkContext?.name || check.check_id) + " · " + e(check.reason || "—") : row ? "—" : e(item.input_ref)}</td>
      <td><button class="text-button" type="button" data-action="${hasResult ? "case" : "spec"}"
        data-id="${e(item.case_id)}">${hasResult ? "查看七维" : "查看标准"}<span class="sr-only"> · ${e(item.title)}</span></button></td>
    </tr>`;
  }).join("") || `<tr><td class="empty-cell" colspan="4">导入套题后可查看用例和评分标准。</td></tr>`;
  $("results-note").hidden = !!report || (!state.suite && !run);
  $("results-note").textContent = run?.status === "cancelled"
    ? `这次运行已取消。已完成 ${run.finished_cases} / ${run.total_cases} 轮。`
    : run?.status === "failed" ? run.error?.message || "这次运行失败。"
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
        <div class="trajectory-views" role="group" aria-label="轨迹视图">
          <button type="button" data-trace-view="cards" aria-pressed="${state.traceView === "cards"}" aria-controls="trajectory-cards">轨迹卡片</button>
          <button type="button" data-trace-view="json" aria-pressed="${state.traceView === "json"}" aria-controls="trajectory-json">JSON 视图</button>
        </div>
      </div>
    </div>
    ${state.returnCheck ? '<button type="button" class="text-button" data-explanation-action="back-check">返回检查项</button>' : ""}
    <p class="trajectory-empty" id="trajectory-empty" role="status" hidden></p>
    <div class="trajectory-cards" id="trajectory-cards" hidden></div>
    <pre class="json-display trajectory-json" id="trajectory-json" tabindex="0" aria-label="轨迹 JSON" hidden></pre>
  </section>`;
}

function selectedAttempt() {
  const attempts = state.detail?.attempts ?? [state.detail];
  return attempts.find((attempt, i) => (attempt?.repeat_index ?? i) === state.detailRepeat);
}

function selectedTrace() {
  const attempt = selectedAttempt();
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
    const title = traceLabel(traceTypes, event.type) + (role ? " · " + traceLabel(traceRoles, role) : "");
    const name = traceText(event.data?.tool, event.data?.tool_name, event.data?.name);
    groups.at(-1).cards.push(`<details class="trajectory-event" data-trace-index="${index}" data-trace-id="${e(event.id)}">
      <summary><span class="trajectory-chevron" aria-hidden="true">›</span>
        <span class="trajectory-sequence">#${e(event.seq ?? index)}</span>
        <strong>${e(title)}</strong>${name ? `<code>${e(name)}</code>` : ""}${event.data?.status != null ? `<small>${e(event.data.status)}</small>` : ""}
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
  empty.textContent = trace === null ? (selectedAttempt()?.observation?.trace === false ? "本次执行未采集轨迹。" : "历史记录未注明是否采集轨迹。") : "已采集轨迹，共 0 条事件。";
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

function formatValue(value, kind) {
  if (!value) return "<span class='subtle'>无法核实</span>";
  if (kind === "exists" && Object.hasOwn(value, "exists")) return e(value.exists ? "存在" : "不存在") + (Object.hasOwn(value,"value") ? ` <code>${e(JSON.stringify(value.value))}</code>` : "");
  if (kind === "exists" && value.kind === "exists" && Object.hasOwn(value,"value")) return e(value.value ? "应该存在" : "应该不存在");
  if (kind === "length" && Object.hasOwn(value,"length")) return `${e(value.length)} <small>（实际长度）</small>${Object.hasOwn(value,"value") ? `<details><summary>原始值</summary><pre>${e(JSON.stringify(value.value,null,2))}</pre></details>` : ""}`;
  if (Object.hasOwn(value,"value")) {
    const raw = JSON.stringify(value.value, null, 2);
    if (raw === undefined) return '<span class="subtle">未提供</span>';
    return raw.length > 160 ? `<details><summary><code>${e(raw.slice(0,120))}…</code> · 展开完整值</summary><pre>${e(raw)}</pre></details>` : `<code>${e(raw)}</code>`;
  }
  if (value.truncated) return `<code>${e(value.preview)}…</code> <small>完整值见执行记录</small>`;
  if (value.rubric) return e(value.rubric);
  return `<span class="subtle">${e(observationLabels[value.state] || "未提供")}</span>`;
}

function renderCheck(check, attempt, index, evaluated) {
  const evidenceSource = ref => {
    const root = String(ref).replace(/^\$\.?/,"").split(/[:.\[]/)[0];
    return {trace:"执行轨迹",trace_spans:"SDK Span",output:"执行输出",turn:"多轮记录",turns:"多轮记录",metrics:"执行指标",business_state:"业务状态",artifacts:"产物",execution:"执行状态",judge:"裁判",error:"异常",observation:"观测标记"}[root] || "记录字段";
  };
  const refs = (check.evidence || []).map((item) => `
    <details class="payload-details evidence-ref" data-attempt="${index}" data-ref="${e(item.ref)}" data-evidence-state="${e(item.state)}">
      <summary><code>${e(item.ref)}</code> · ${e(evidenceSource(item.ref))} · ${e(item.state === "observed" ? "已观测" : observationLabels[item.state] || "无法核实")}</summary><pre class="json-display"></pre>
      ${item.span_ref ? `<a class="text-link evidence-span" href="${e(traceHref(item.span_ref))}">定位 Span</a>` : ""}
      ${item.trace_event_id ? `<button type="button" class="text-button evidence-jump" data-explanation-action="jump-trace" data-event-id="${e(item.trace_event_id)}" data-check-id="${e(check.check_id)}">跳到轨迹 #${e(item.trace_seq)}</button>` : ""}
    </details>`).join("");
  const kind = check.target?.kind;
  const title = checkName(check);
  return `<li class="explain-check" data-check-id="${e(check.check_id)}" data-check-status="${e(check.status || "pending")}">
    <div class="check-header"><h3>${e(title)}</h3>${evaluated ? badge(check.status) : badge("pending", check.applicable === false ? "不适用（定义）" : "待评测")}
      <span class="subtle">${check.required ? "必测" : "选测"}</span>
      ${evaluated && check.status === "fail" && canTeach(attempt) ? `<button class="text-button" type="button" data-action="teach" data-id="${e(check.check_id)}">以此补教</button>` : ""}</div>
    <code class="check-identity">${e(check.check_id)}</code>
    <div class="check-purpose"><b>评测目的</b><span>${e(check.purpose || "未填写评测目的")}</span></div>
    <div class="check-field"><b>检查字段 / 方法</b><code>${e(check.source || "内置规则，多证据")}</code><span>${e(methods[check.type] || check.type || "内置规则")}</span></div>
    ${check.criterion ? `<p><b>评分标准：</b>${e(check.criterion)}</p>` : ""}
    <div class="check-values"><div><b>预期值 / 标准</b><div>${formatValue(check.target,kind)}</div>${check.target?.reference ? `<small>引用 <code>${e(check.target.reference)}</code></small>` : ""}</div>
      <div><b>实际值 / 证据</b><div>${formatValue(evaluated ? check.actual : {state:"not_run"},kind)}</div></div></div>
    ${check.type === "judge" && evaluated ? `<p><b>裁判：</b>${e(check.usage?.model || "LLM Judge")} · 得分 ${e(check.score ?? "—")}</p>` : ""}
    ${check.applicability_reason ? `<p><b>不适用原因：</b>${e(check.applicability_reason)}</p>` : ""}
    ${evaluated ? `<div class="check-reason"><b>判定原因</b><span>${check.display_reason ? e(check.display_reason) + " " : ""}${e(check.reason || "未记录")}</span></div><div class="check-evidence"><b>证据引用</b>${refs || '<p>无实际引用证据</p>'}</div>` : ""}</li>`;
}

function renderContext(context, selection, evaluated) {
  const input = context?.input;
  const text = typeof input === "string" ? input : input && (input.message ?? input.text ?? input.query);
  const data = Object.fromEntries(["input","turns","expected","tags"].filter(k => Object.hasOwn(context || {},k)).map(k=>[k, context[k]]));
  const goal = context?.scenario_goal;
  const run = state.report || state.run;
  const attempts = evaluated ? selection.attempts || [selection] : [];
  const checkSummary = attempts.length ? checkStatuses.map(status=>`${label(status)} ${attempts.reduce((n,row)=>(row.checks || []).filter(c=>c.status===status).length+n,0)}`).join(" · ") : "";
  return `<section class="case-context"><div class="context-heading"><h3>Case 场景概览</h3><span class="subtle">${e(context?.case_id || selection.case_id)} · v${e(context?.case_version ?? selection.case_version ?? "—")}</span></div>
    <h4>${e(context?.title || selection.title || titleFor(selection.case_id))}</h4>
    <p>${e(context?.description || "该 Case 未提供业务场景描述")}</p>
    ${goal ? `<p><strong>任务目标：</strong>${e(goal)}</p>` : ""}
    ${text != null ? `<div class="context-input"><b>输入场景</b><p>${e(typeof text === "string" ? text : JSON.stringify(text))}</p></div>` : ""}
    ${input && typeof input === "object" && !Array.isArray(input) ? `<dl class="context-fields">${Object.entries(input).filter(([key])=>!["message","text","query"].includes(key)).slice(0,6).map(([key,value])=>`<div><dt>${e(key)}</dt><dd>${formatValue({state:"observed",value})}</dd></div>`).join("")}</dl>` : ""}
    ${context?.turns?.length ? `<ol class="context-turns">${context.turns.map((turn,i)=>`<li><strong>计划第 ${i+1} 轮：</strong><code>${e(JSON.stringify(turn))}</code></li>`).join("")}</ol>` : ""}
    ${attempts.length ? `<p>${badge(aggregateStatus(attempts))} · ${attempts.length} 次已完成执行记录 · ${e(checkSummary)}</p>` : ""}
    <details class="payload-details"><summary>输入、轮次与预期定义</summary><pre class="json-display">${e(JSON.stringify(data,null,2))}</pre></details>
    <p class="subtle">${evaluated ? `Run ${e(short(run?.run_id))} · Suite v${e(run?.suite_version)} · 评分快照 ${e(short(run?.scoring_revision))}${run?.source_run_id ? " · 来源运行 " + e(short(run.source_run_id)) : ""} · ${state.detailExplanation?.context_origin === "persisted_result" ? "历史报告（仅已存标准）" : "运行冻结标准"}` : `测试集 v${e(state.suite?.suite_version)} · 标准预览`}</p></section>`;
}

function renderExecution(attempt) {
  if (!attempt) return "";
  const execution = attempt.execution || {};
  const metric = attempt.metrics || {};
  const values = [["执行状态",label(execution.status)], ["任务",attempt.source_task_id], ["HTTP 状态",execution.http_status], ["外部状态",execution.external_status], ["会话",attempt.session_id], ["整次执行耗时 (ms)",execution.elapsed_ms], ["HTTP 请求耗时 (ms)",execution.http_elapsed_ms], ["Agent 自报耗时 (ms)",metric.agent_elapsed_ms], ["Agent Token",metric.agent_tokens], ["Agent 费用",metric.agent_cost]];
  return `<section class="execution-readable"><h3>执行记录 · 第 ${e((attempt.repeat_index ?? 0)+1)} 次</h3><dl class="execution-facts">${values.map(([key,value])=>`<div><dt>${e(key)}</dt><dd>${e(value == null ? "未提供" : value)}</dd></div>`).join("")}</dl>
    ${execution.error || attempt.evaluation_error || Object.keys(attempt.evidence_issues || {}).length ? `<details class="payload-details" open><summary>执行或证据异常</summary><pre class="json-display">${e(JSON.stringify({error:execution.error,evaluation_error:attempt.evaluation_error,evidence_issues:attempt.evidence_issues},null,2))}</pre></details>` : ""}
    ${attempt.trace_refs?.length ? `<div class="toolbar trace-actions">${attempt.trace_refs.map(ref => `<a class="text-link" href="${e(traceHref({ ...ref, snapshot_id: attempt.trace_snapshot_id }))}">第 ${e(ref.turn_index + 1)} 轮 Trace</a>`).join("")}</div>` : ""}
    ${turnEvidence(attempt)}<details class="payload-details"><summary>最终输出</summary><pre class="json-display">${e(attempt.observation?.input_output === false ? "未采集有效输出" : JSON.stringify(attempt.output,null,2) ?? "未提供")}</pre></details></section>`;
}

function renderEvidence() {
  const selection = state.detail;
  $("evidence-panel").hidden = !selection;
  if (!selection) return;
  const evaluated = Object.hasOwn(selection, "source_task_id");
  const attempts = selection.attempts ?? [selection];
  const explanation = state.detailExplanation;
  const context = evaluated ? explanation?.context : selection.explanation;
  const selected = evaluated ? selectedAttempt() : selection;
  const selectedIndex = evaluated ? attempts.indexOf(selected) : 0;
  const checkRows = evaluated ? explanation?.attempts?.find(a=>a.repeat_index === state.detailRepeat)?.checks ?? [] : context?.checks ?? [];
  const filtering = check => (state.checkFilter === "all" || (check.status || "pending") === state.checkFilter)
    && (!state.checkSearch || [check.check_id,check.name,check.purpose,check.source,check.criterion].some(value=>String(value || "").toLowerCase().includes(state.checkSearch.toLowerCase())));
  $("evidence-title").textContent = evaluated ? "检查与证据" : "评判标准";
  const title = context?.title ?? selection.title ?? titleFor(selection.case_id);
  $("evidence-meta").textContent = evaluated ? `${title} · 7 个维度 · ${attempts.length} 次执行` : title;
  const headers = evaluated ? attempts.map((attempt, index) => {
    const counts = checkStatuses.map((status) => {
      const count = (attempt.checks || []).filter((check) => check.status === status).length;
      return count ? `${label(status)} ${count}` : "";
    }).filter(Boolean).join(" · ");
    const execution = attempt.execution;
    const http = attempt.source === "external_http" && execution
      ? `<small>${e(label(execution.status))} · HTTP ${e(execution.http_status ?? "—")} · ${e(execution.http_elapsed_ms)} ms${execution.external_status ? " · " + e(execution.external_status) : ""}</small>`
      : "";
    return `<th scope="col">${attemptLabel(attempt, index)}<small>${counts}</small>${http}</th>`;
  }).join("") : "";
  const rows = Object.entries(dimensions).map(([key, name]) => {
    const groups = attempts.map((attempt) => (attempt.checks || []).filter((check) => check.dimension === key));
    const definitions = context?.checks?.filter(check=>check.dimension === key) ?? groups[0];
    const count = new Set(definitions.map(check=>check.check_id)).size;
    const unavailable = evaluated && explanation?.context_origin === "persisted_result" && !Array.isArray(selection.checks);
    const heading = `<span><strong>${name}</strong><small>${e(dimensionRoles[key])}</small><small>${count ? count + " 项检查" : unavailable ? "历史未保存检查定义" : "未配置检查（引擎 NA）"}</small></span>`;
    const statuses = evaluated ? attempts.map((attempt, index) => {
      const status = attempt.dimensions?.[key] ??
        ["fail", "unknown", "pass"].find((value) => groups[index].some((check) => check.status === value)) ?? "na";
      return `<td><button type="button" class="dimension-status" data-explanation-action="matrix" data-repeat="${attempt.repeat_index ?? index}" data-dimension="${key}" aria-label="${e(attemptLabel(attempt,index)+" "+name)}">${badge(unavailable ? "unknown" : status, unavailable ? "未保存" : !groups[index].length ? "未配置" : status === "na" ? "不适用" : label(status))}</button></td>`;
    }).join("") : "";
    const id = `dimension-detail-${key}`;
    const open = state.expandedDimensions.has(key);
    const button = `<button class="dimension-toggle" type="button" data-action="dimension"
      data-dimension="${key}" aria-expanded="${open}" aria-controls="${id}"><span class="dimension-chevron" aria-hidden="true">›</span>${heading}</button>`;
    const row = `<tr class="dimension-row"><th scope="row">${count ? button : heading}</th>${statuses}</tr>`;
    if (!count) return row;
    return row + `<tr class="dimension-detail" id="${id}" ${open ? "" : "hidden"}><td colspan="${evaluated ? attempts.length + 1 : 1}"><div data-check-group="${key}"></div></td></tr>`;
  }).join("");

  const records = evaluated ? `<details class="payload-details record-list"><summary>执行记录 JSON</summary>${
    attempts.map((attempt, index) => `<details class="payload-details record-detail" data-attempt="${index}">
      <summary>${attemptLabel(attempt, index)} · 任务 ${e(short(attempt.source_task_id))}</summary>
      <div class="record-content"></div></details>`).join("")}</details>`
    : `<details class="payload-details record-list"><summary>用例预期 JSON</summary><pre class="json-display">${
      e(JSON.stringify({ input: selection.input, turns: selection.turns, expected: selection.expected }, null, 2))}</pre></details>`;
  const wideTable = attempts.length > 2 ? " many-attempts" : "";
  const controls = `<div class="explanation-toolbar">
    ${evaluated ? `<label class="trajectory-attempt">执行次数 <select id="trajectory-attempt">${attempts.map((a,i)=>`<option value="${a.repeat_index ?? i}" ${(a.repeat_index ?? i) === state.detailRepeat ? "selected" : ""}>${attemptLabel(a,i)}</option>`).join("")}</select></label>` : ""}
    ${evaluated && ["external_http", "submitted"].includes(selected?.data_kind) && state.report?.run_id ? '<button type="button" class="text-button" data-center="mine-current">加入 Case 候选池</button>' : ""}
    <div class="trajectory-views" role="group" aria-label="检查项目展示方式"><button type="button" data-check-mode="cards" aria-pressed="${state.checkMode === "cards"}">检查卡片</button><button type="button" data-check-mode="list" aria-pressed="${state.checkMode === "list"}">检查列表</button></div>
    <label class="filter">判定 <select id="check-filter"><option value="all">全部</option>${checkStatuses.map(s=>`<option value="${s}" ${s === state.checkFilter ? "selected" : ""}>${label(s)}</option>`).join("")}</select></label>
    <label class="filter">搜索 <input type="search" id="check-search" value="${e(state.checkSearch)}" placeholder="名称 / ID / 字段"></label></div>`;
  const trialGap = evaluated && selected?.source === "external_http"
    ? '<div class="interface-gap trial-gap"><strong>后端接口未实现</strong><p>单独取消或重跑一个 Trial。现有的取消操作作用于整个 Run。</p></div>' : "";
  $("evidence-content").innerHTML = renderContext(context, selection, evaluated) + controls + trialGap + `<div class="table-scroll" role="region" aria-labelledby="evidence-title" tabindex="0">
    <table class="dimension-table${wideTable}" style="--attempt-count: ${attempts.length}">
    <thead><tr><th scope="col">维度与检查标准</th>${headers}</tr></thead>
    <tbody>${rows}</tbody></table></div>${evaluated ? renderExecution(selected) + renderTrajectory(attempts) : ""}${records}`;
  renderCheckGroups();
  if (evaluated) updateTrajectoryAttempt();

  function renderCheckGroups() {
    for (const container of $("evidence-content").querySelectorAll("[data-check-group]")) {
      const filtered = checkRows.filter(check=>check.dimension === container.dataset.checkGroup && filtering(check));
      container.innerHTML = filtered.length ? `<ul class="check-list ${state.checkMode === "list" ? "check-list-view" : "check-cards"}">${filtered.map(check=>renderCheck(check, selected, selectedIndex, evaluated)).join("")}</ul>` : `<p class="subtle">没有符合当前条件的检查项。${!context ? "解释数据不可用。" : ""}</p>`;
    }
  }
}

$("evidence-content").addEventListener("change", ({ target }) => {
  if (target.id === "trajectory-attempt") {
    state.detailRepeat = Number(target.value);
    state.returnCheck = null;
    renderEvidence();
    $("trajectory-attempt").focus();
  } else if (target.id === "check-filter") {
    state.checkFilter = target.value;
    renderEvidence();
    $("check-filter").focus();
  } else if (target.id === "check-search") {
    state.checkSearch = target.value;
    renderEvidence();
    $("check-search").focus();
  }
});

$("evidence-content").addEventListener("click", ({ target }) => {
  const mode = target.closest("button[data-check-mode]");
  if (mode) {
    state.checkMode = mode.dataset.checkMode;
    renderEvidence();
    $("evidence-content").querySelector(`[data-check-mode="${state.checkMode}"]`).focus();
    return;
  }
  const link = target.closest("button[data-explanation-action]");
  if (link) {
    const kind = link.dataset.explanationAction;
    if (kind === "matrix") {
      state.detailRepeat = Number(link.dataset.repeat);
      state.expandedDimensions.add(link.dataset.dimension);
      renderEvidence();
      $("dimension-detail-"+link.dataset.dimension)?.scrollIntoView({block:"nearest"});
    } else if (kind === "jump-trace") {
      state.returnCheck = link.dataset.checkId;
      state.traceView = "cards";
      renderEvidence();
      const event = Array.from($("trajectory-cards").querySelectorAll("[data-trace-id]")).find(item=>item.dataset.traceId === link.dataset.eventId);
      if (event) { event.open = true; event.scrollIntoView({block:"center"}); event.querySelector("summary").focus(); }
    } else if (kind === "back-check") {
      const id = state.returnCheck;
      state.returnCheck = null;
      renderEvidence();
      const check = Array.from($("evidence-content").querySelectorAll("[data-check-id]")).find(item=>item.dataset.checkId === id);
      if (check) { check.scrollIntoView({block:"center"}); check.querySelector("summary, button")?.focus(); }
    }
    return;
  }
  const button = target.closest("button[data-trace-view], button[data-trace-action]");
  if (!button) return;
  if (button.dataset.traceView) {
    state.traceView = button.dataset.traceView;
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
      const value = target.dataset.evidenceState === "observed" ? resolveReference(attempt, target.dataset.ref) : undefined;
      output.textContent = value === undefined ? (observationLabels[target.dataset.evidenceState] || "该记录中没有对应值。") : JSON.stringify(value, null, 2);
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
  const changes = result.changes.map((change) => {
    const pair = comparison.explanations?.[change.case_id] || {};
    const lookup = value => value?.attempts?.find(a => a.repeat_index === (change.repeat_index ?? 0))?.checks?.find(c=>c.check_id === change.check_id);
    const before = lookup(pair.before), after = lookup(pair.after);
    const side = (heading, check) => `<section><h4>${heading}</h4>${check ? `<strong>${e(checkName(check))}</strong><p>${e(check.purpose || "未填写评测目的")}</p><p><b>预期：</b>${formatValue(check.target,check.target?.kind)}</p><p><b>实际：</b>${formatValue(check.actual,check.target?.kind)}</p><p><b>原因：</b>${e(check.reason || "—")}</p><details><summary>证据引用</summary><pre>${e(JSON.stringify(check.evidence_refs,null,2))}</pre></details>` : `<p>${e((heading === "基线" ? change.before : change.after) ? "历史解释未保存" : "未定义检查")}</p>`}</section>`;
    return `<div class="change-item">
    <strong>${e(pair.after?.context?.title || pair.before?.context?.title || change.case_id)} · 第 ${(change.repeat_index ?? 0)+1} 次</strong><code>${e(change.check_id)}</code>
    <div class="status-transition">${change.before ? badge(change.before) : badge("na", "未定义")} <span aria-label="变为">→</span> ${change.after ? badge(change.after) : badge("na", "未定义")}</div>
    <details class="comparison-explanation"><summary>前后标准与实际证据</summary><div class="comparison-sides">${side("基线", before)}${side("候选", after)}</div></details>
  </div>`; }).join("");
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

function renderHistoryVersions() {
  const versions = $("history-version");
  const selected = versions.value;
  const suiteId = $("history-suite").value;
  const available = state.suites.filter((suite) => suite.suite_id === suiteId).map((suite) => suite.suite_version);
  versions.replaceChildren(new Option("全部版本", ""), ...available.map((version) => new Option("v" + version, version)));
  versions.value = available.includes(selected) ? selected : "";
}

function renderHistory() {
  const result = state.history;
  const suiteSelect = $("history-suite");
  const selected = suiteSelect.value;
  const suites = new Map(state.suites.map((suite) => [suite.suite_id, suite.title]));
  suiteSelect.innerHTML = '<option value="">全部测试集</option>' + Array.from(suites, ([id, title]) =>
    `<option value="${e(id)}">${e(title)} · ${e(id)}</option>`).join("");
  suiteSelect.value = suites.has(selected) ? selected : "";
  renderHistoryVersions();
  $("history-count").textContent = result ? `${result.total} 条运行` : "";
  $("history-rows").innerHTML = result?.items.map((run) => `<tr>
    <td><code title="${e(run.run_id)}">${e(short(run.run_id))}</code></td>
    <td>${e(run.suite_title || suites.get(run.suite_id) || run.suite_id)} <code>v${e(run.suite_version)}</code></td>
    <td>${e(label(run.mode))}</td>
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
  if (typeof renderCaseCenter === "function") renderCaseCenter();
  renderAgents();
  syncControls();
}


async function viewRun(runId, { caseId, trialId } = {}) {
  const run = await api(`/runs/${escId(runId)}`);
  if (run.suite_id !== state.suite?.suite_id || run.suite_version !== state.suite?.suite_version) {
    const suite = state.suites.find((item) => item.suite_id === run.suite_id && item.suite_version === run.suite_version);
    if (suite) await selectSuite(suite, false);
    else Object.assign(state, { suite: null, cases: [], active: null, candidate: null, comparison: null });
  }
  const report = run.status === "completed" ? await api(`/runs/${escId(runId)}/report`) : null;
  if (caseId) {
    const path = "/runs/" + escId(runId) + "/cases/" + escId(caseId);
    const [detail, explanation] = await Promise.all([api(path), api(path + "/explanation")]);
    const attempt = trialId && (detail.attempts || [detail]).find(row => row.trial_id === trialId);
    if (trialId && !attempt) throw new RequestError("找不到链接指定的用例执行轮次。");
    Object.assign(state, { run, report });
    setDetail(detail, explanation, attempt?.repeat_index);
    return;
  }
  const selected = report?.cases.find(failedCheck) ?? report?.cases[0];
  const attempts = selected && report.cases.filter((entry) => entry.case_id === selected.case_id);
  const detail = attempts?.length > 1 ? { ...selected, attempts } : selected ?? null;
  const explanation = detail ? await api(`/runs/${escId(runId)}/cases/${escId(detail.case_id)}/explanation`) : null;
  Object.assign(state, { run, report });
  setDetail(detail, explanation);
}

async function compareRuns(baselineId, candidateId) {
  const [result, run] = await Promise.all([
    api(`/comparisons?${query({ baseline_run_id: baselineId, candidate_run_id: candidateId })}`),
    api(`/runs/${escId(candidateId)}`),
  ]);
  const version = run.rule_version_id ? await api("/rule-versions/" + escId(run.rule_version_id)) : null;
  const explanations = {};
  const identities = [...new Set(result.changes.map(row=>row.case_id))];
  const load = (runId, id) => api(`/runs/${escId(runId)}/cases/${escId(id)}/explanation`).catch(() => null);
  for (let i=0;i<identities.length;i+=4) {
    await Promise.all(identities.slice(i,i+4).map(async id=>{
      const [before,after] = await Promise.all([load(baselineId,id),load(candidateId,id)]);
      explanations[id] = {before,after};
    }));
  }
  state.comparison = { result, candidate: version, explanations };
}

async function compareCandidate() {
  const { candidate, report } = state;
  if (candidate?.source && report?.rule_version_id === candidate.id) {
    await compareRuns(candidate.source.run_id, report.run_id);
  }
}

const terminalRun = (status) => ["completed", "failed", "cancelled"].includes(status.status);
const canCancelRun = (run) => ["queued", "running"].includes(run?.status);

function displayRunProgress(status) {
  if (state.run?.run_id === status.run_id && (state.run.event_cursor ?? 0) > (status.event_cursor ?? 0)) return;
  Object.assign(state, { run: status, report: null, detail: null });
  renderResults();
  renderEvidence();
  setNotice("");
}

function streamRun(path, starting, deadline) {
  if (typeof EventSource !== "function") return Promise.resolve(null);
  return new Promise((resolve) => {
    const stream = new EventSource(prefix + path + "/events?" + query({ after: starting.event_cursor ?? 0 }));
    let status = starting;
    let idleTimer;
    let reconnecting = false;
    const refresh = setInterval(() => renderRunProgress(status), 1000);
    const overall = setTimeout(() => close(null), Math.max(0, deadline - Date.now()));
    function close(result) {
      clearInterval(refresh);
      clearTimeout(overall);
      clearTimeout(idleTimer);
      stream.close();
      resolve(result);
    }
    function resetTimer(timeout) {
      clearTimeout(idleTimer);
      idleTimer = setTimeout(() => close(null), timeout);
    }
    const accept = (message) => {
      try {
        const event = JSON.parse(message.data);
        if (event.run_id !== status.run_id) return;
        if (event.type !== "progress.reset" && event.event_id <= (status.event_cursor ?? 0)) return;
        status = { ...status, ...event.data, event_cursor: event.event_id };
        resetTimer(20000);
        if (terminalRun(status)) close(status);
        else displayRunProgress(status);
      } catch {
        close(null);
      }
    };
    for (const kind of ["progress.updated", "progress.reset", "run.started", "trial.started",
      "trial.completed", "trial.failed", "evaluation.started", "evaluation.completed",
      "run.completed", "run.failed", "run.cancellation_requested", "run.cancelled"]) {
      stream.addEventListener(kind, accept);
    }
    stream.addEventListener("open", () => {
      reconnecting = false;
      resetTimer(20000);
    });
    stream.addEventListener("heartbeat", () => resetTimer(20000));
    stream.addEventListener("error", () => {
      if (!reconnecting) resetTimer(3100);
      reconnecting = true;
    });
    resetTimer(3100);
  });
}

async function followRun(job) {
  const path = `/runs/${escId(job.run_id)}`;
  const deadline = Date.now() + 120000;
  let status = await api(path);
  if (!terminalRun(status)) {
    displayRunProgress(status);
    status = await streamRun(path, status, deadline) ?? await api(path);
  }
  while (!terminalRun(status) && Date.now() < deadline) {
    displayRunProgress(status);
    await new Promise((resolve) => setTimeout(resolve, 1000));
    status = await api(path);
  }
  if (!terminalRun(status)) throw new RequestError("运行尚未完成。重试可继续查询同一次运行。");
  await viewRun(job.run_id);
  if (state.suite) await Promise.all([loadRuns(), loadRules()]);
  if (status.status === "cancelled") return;
  if (status.status !== "completed") throw new RequestError(status.error?.message || "运行执行失败。");
  await compareCandidate();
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

function openImport(version = null, fromRun = false) {
  Object.assign(state, { importVersion: version, imported: null, submitRun: null, importFromRun: fromRun });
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
      const preview = await api("/suites/validate", payload);
      $("import-preview").innerHTML = `<strong>${e(preview.title)} · ${preview.cases.length} 道用例 · ${preview.cases.filter(c=>c.enabled !== false).length} 道启用</strong>
        ${preview.warnings.length ? `<p>${preview.warnings.length} 条说明完整性提示（允许导入旧 Case）</p><details><summary>查看提示</summary><ul>${preview.warnings.map(w=>`<li>${e(w.case_id)} · ${e(w.check_id || w.path)}：${e(w.message)}</li>`).join("")}</ul></details>` : '<p>解释元数据完整。</p>'}
        ${preview.cases.map(c=>`<details class="payload-details"><summary>${e(c.title)} · ${c.checks.length} 项检查</summary><p>${e(c.description || c.scenario_goal || "未提供场景说明")}</p><ul class="check-list">${c.checks.map(check=>renderCheck(check,null,0,false)).join("")}</ul></details>`).join("")}`;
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
$("history-start").addEventListener("click", () => openRunForm());
$("history-refresh").addEventListener("click", () => action(loadHistory, { retry: true }));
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
    if (state.importFromRun) {
      state.importFromRun = false;
      openRunForm(null, "external_http");
    }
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

for (const id of Object.keys(historyFilters)) {
  $(id).addEventListener("change", () => {
    if (id === "history-suite") {
      $("history-version").value = "";
      renderHistoryVersions();
    }
    state.historyOffset = 0;
    action(loadHistory, { retry: true });
  });
}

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
  const { action: kind, id, version } = target.dataset;
  if (kind === "dimension") {
    const details = $(target.getAttribute("aria-controls"));
    details.hidden = !details.hidden;
    if (details.hidden) state.expandedDimensions.delete(target.dataset.dimension);
    else state.expandedDimensions.add(target.dataset.dimension);
    target.setAttribute("aria-expanded", String(!details.hidden));
    return;
  }
  if (["create-case", "edit-case", "version-case", "detail-case"].includes(kind)) {
    if (version && $("center-dialog").open) $("center-dialog").close();
    handleCatalog(kind, id, version);
    return;
  }
  if (kind === "create-agent" || kind === "edit-agent") {
    openAgentEditor(id);
    return;
  }
  if (kind === "verify-sdk") {
    openSdkVerification(id);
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
    const path = kind === "case" ? `/runs/${escId(state.report?.run_id ?? state.run.run_id)}/cases/${escId(id)}`
      : `/suites/${escId(suite.suite_id)}/versions/${escId(suite.suite_version)}/cases/${escId(id)}/spec`;
    action(async () => {
      const [detail, explanation] = await Promise.all([api(path), kind === "case" ? api(path + "/explanation") : Promise.resolve(null)]);
      setDetail(detail, explanation);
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

async function reloadCatalog(preferred = state.suite, loadLatest = true) {
  const [suites, cases] = await Promise.all([listAll("/suites"), listAll("/cases")]);
  state.suites = suites;
  state.catalogCases = cases;
  const selected = state.suites.find((suite) => preferred && suiteKey(suite) === suiteKey(preferred)) || state.suites[0];
  if (selected) await selectSuite(selected, loadLatest);
  else Object.assign(state, { suite: null, cases: [], run: null, report: null, detail: null,
    runs: [], active: null, versions: null, version: null, comparison: null });
}

function catalogButton(kind, id, label) {
  return `<button class="text-button" type="button" data-action="${e(kind)}" data-id="${e(id)}">${e(label)}</button>`;
}

function showCatalog({ path, method = "POST", title, help, value, readOnly = false }) {
  state.editor = { path, method };
  $("catalog-title").textContent = title;
  $("catalog-help").textContent = help;
  $("catalog-editor").hidden = method === "DELETE";
  $("catalog-json").readOnly = readOnly;
  $("catalog-json").value = value === undefined ? "" : JSON.stringify(value, null, 2);
  $("catalog-preview-button").hidden = !path.startsWith("/cases");
  $("catalog-preview").hidden = true;
  $("catalog-preview").replaceChildren();
  $("catalog-save").hidden = readOnly;
  $("catalog-save").textContent = method === "DELETE" ? "删除版本" : "保存";
  $("catalog-error").hidden = true;
  $("catalog-dialog").showModal();
}

$("catalog-preview-button").addEventListener("click", () => action(async()=>{
  let payload;
  try { payload = JSON.parse($("catalog-json").value); }
  catch { throw new RequestError("请输入合法 Case JSON 后再预览。"); }
  const preview = await api("/suites/validate",{suite_id:"case-preview",title:"Case 预览",cases:[payload]});
  const context = preview.cases[0];
  const readOnly = $("catalog-json").readOnly;
  state.editor.previewText = $("catalog-json").value;
  $("catalog-preview").innerHTML = `<h3>${e(context.title)} · ${context.checks.length} 项检查</h3>
    <p>${e(context.description || "未填写场景说明")}</p>
    ${readOnly ? `<p>${e(context.scenario_goal || "未填写任务目标")}</p>` : `<label class="stack">补充任务目标<textarea id="catalog-scenario-goal" rows="2" maxlength="1000">${e(context.scenario_goal || "")}</textarea></label>`}
    ${context.checks.map(check=>`<section class="metadata-editor" data-metadata-check="${e(check.check_id)}"><h4>${e(check.check_id)}</h4><p class="subtle">${e(dimensions[check.dimension])} · ${e(check.source || "内置检查")} · ${e(methods[check.type])}</p><p><b>预期：</b>${formatValue(check.target,check.target?.kind)}</p>${readOnly ? `<p><b>名称：</b>${e(checkName(check))}</p><p><b>目的：</b>${e(check.purpose || "未填写评测目的")}</p>` : `<label class="stack">检查名称<input data-meta-field="name" maxlength="120" value="${e(payload.explainability?.checks?.[check.check_id]?.name || "")}"></label><label class="stack">评测目的<textarea data-meta-field="purpose" rows="2" maxlength="1000">${e(check.purpose || "")}</textarea></label>${check.applicable === false ? `<label class="stack">不适用原因<textarea rows="2" maxlength="500" data-meta-field="applicability_reason">${e(check.applicability_reason || "")}</textarea></label>` : ""}`}</section>`).join("")}
    ${readOnly ? "" : '<button type="button" class="button secondary" id="catalog-apply-metadata">将说明应用到 Case JSON</button>'}`;
  $("catalog-preview").hidden = false;
}, {target:"catalog-error"}));

$("catalog-preview").addEventListener("click", ({target})=>{
  if (target.id !== "catalog-apply-metadata" || $("catalog-json").readOnly) return;
  if (state.editor.previewText !== $("catalog-json").value) {
    showError(new RequestError("Case JSON 已变化，请重新预览后再应用说明。"),"catalog-error"); return;
  }
  const payload = JSON.parse($("catalog-json").value);
  const metadata = {version:"1", checks:{}};
  const goal = $("catalog-scenario-goal").value.trim();
  if (goal) metadata.scenario_goal = goal;
  for (const item of $("catalog-preview").querySelectorAll("[data-metadata-check]")) {
    const fields = Object.fromEntries(Array.from(item.querySelectorAll("[data-meta-field]")).filter(input=>input.value.trim()).map(input=>[input.dataset.metaField,input.value.trim()]));
    if (Object.keys(fields).length) metadata.checks[item.dataset.metadataCheck] = fields;
  }
  if (goal || Object.keys(metadata.checks).length || Object.hasOwn(payload,"explainability")) payload.explainability = metadata;
  else delete payload.explainability;
  $("catalog-json").value = JSON.stringify(payload,null,2);
  $("catalog-preview").hidden = true;
  $("catalog-error").hidden = true;
});

function handleCatalog(kind, id, version) {
  if (kind === "create-case") {
    showCatalog({ path: "/cases", title: "创建用例", help: "用 expected 和 checks 填写评分标准。多轮输入使用 turns。",
      value: { case_id: "", title: "", input: { message: "" }, expected: {},
        checks: [{ check_id: "has-answer", dimension: "result", type: "exists", source: "output.answer", required: true }] } });
    return;
  }
  if (kind.endsWith("-case")) {
    action(async () => {
      const path = "/cases/" + escId(id);
      const item = await api(path + (version ? "?" + query({ version }) : ""));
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
  return '<details class="payload-details"><summary>实际轮次输入与输出</summary>' + detail.turns.map((turn) =>
    `<div class="turn-row"><strong>第 ${turn.turn_index+1} 轮</strong><p class="subtle">${e(turn.error ? "执行失败" : turn.observed_output === false ? "未观测输出" : "已记录轮次")} · ${e(turn.elapsed_ms ?? "—")} ms${turn.http_status != null ? " · HTTP "+e(turn.http_status) : ""}${turn.external_task_id ? " · 任务 "+e(short(turn.external_task_id)) : ""}</p><div class="check-values"><div><b>实际输入</b>${formatValue({state:"observed",value:turn.input})}</div><div><b>实际输出</b>${formatValue(turn.observed_output === false ? {state:"unobserved"} : {state:"observed",value:turn.output})}</div></div>${turn.error ? `<p>${e(turn.error.message || turn.error.code)}</p>` : ""}</div>`
  ).join("") + "</details>";
}

function comparisonDetails(result) {
  const keys = ["case_changes", "dimension_changes", "metrics", "judge_totals", "new_failures",
    "fixed_failures", "evidence_gaps"];
  const titles = ["Case 变化", "维度变化", "耗时、Token 和费用", "裁判开销", "新增失败", "已修复失败", "证据缺失"];
  return keys.map((key, index) => {
    const value = result[key];
    if (!value || Array.isArray(value) && !value.length) return "";
    const readable = Array.isArray(value) ? value.map(row => `<div class="comparison-fact"><strong>${e(row.case_id || "")}${row.repeat_index != null ? " · 第 "+(row.repeat_index+1)+" 次" : ""}</strong> ${e(row.check_id || dimensions[row.dimension] || row.metric || "")}${Object.hasOwn(row,"before") || Object.hasOwn(row,"after") ? `<div>${e(label(row.before) ?? "—")} → ${e(label(row.after) ?? "—")}${row.delta != null ? "（变化 "+e(row.delta)+"）" : ""}</div>` : ""}${row.reason ? `<p>${e(row.reason)}</p>` : ""}</div>`).join("") : "";
    return '<details class="payload-details compare-data"><summary>' + titles[index] +
      '</summary>' + readable + '<details><summary>原始对比 JSON</summary><pre class="json-display">' + e(JSON.stringify(value, null, 2)) + "</pre></details></details>";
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
    <td><div class="toolbar agent-row-actions">
      ${catalogButton("verify-sdk", agent.agent_id, "验证 SDK")}
      ${catalogButton("edit-agent", agent.agent_id, "配置与版本")}
    </div></td></tr>`).join("")
    || '<tr><td class="empty-cell" colspan="4">暂无已注册 Agent。</td></tr>';
}

async function copySdkText(value, status, manual) {
  try {
    await navigator.clipboard.writeText(value);
    status.textContent = "已复制。";
  } catch {
    status.textContent = "请手动复制已选中的内容。";
    manual();
  }
}

$("sdk-copy-install").addEventListener("click", () => {
  const command = $("sdk-install");
  copySdkText(command.textContent, $("sdk-install-status"), () => {
    const range = document.createRange();
    range.selectNodeContents(command);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  });
});

$("sdk-copy-guide").addEventListener("click", () => {
  const guide = $("sdk-guide");
  copySdkText(guide.value, $("sdk-copy-status"), () => {
    $("sdk-guide-details").open = true;
    guide.select();
  });
});

function openSdkVerification(id) {
  const agent = state.agents.find((item) => item.agent_id === id);
  if (!agent) return;
  $("sdk-dialog").dataset.agentId = id;
  $("sdk-agent").textContent = `${agent.name} · ${id}`;
  $("sdk-guide-details").open = false;
  $("sdk-guide").value = [
    "请在当前 Python Agent 项目接入项目 B Trace SDK，沿用现有启动、请求与关闭流程。",
    $("sdk-install").textContent,
    `用 agent_id=${JSON.stringify(id)} 创建并复用一个 Client。读取环境变量 PROJECT_B_TRACE_ENDPOINT 和 PROJECT_B_TRACE_API_KEY，凭据仅保留在运行环境。工作台与 Agent 同机时，Collector 地址为 ${location.origin}${prefix}/traces；远程 Agent 使用管理员提供的可达地址。工作台需配置该 Agent 对应的 Collector 密钥引用。`,
    '用 @client.trace("run_agent", "agent") 埋点实际请求入口，并按需记录工具 Span。保持输入、输出和错误详情的默认关闭状态。HTTP 评测请求携带项目 B 关联头时，用 client.trace_context_from_headers 传播；异步任务在实际执行处绑定关联。',
    "先展示改动。审核后运行一次无模型调用的用例，用 client.flush() 等待发送，再到工作台检查 SDK 来源的 Trace、根 Span 和子 Span。服务关闭时执行 client.close()。",
    "https://github.com/NeoSongNB/AI_Test_System/blob/main/sdk/python/docs/ai-integration.md",
  ].join("\n\n");
  $("sdk-copy-status").textContent = "";
  $("sdk-dialog").showModal();
  refreshSdkVerification();
}

function refreshSdkVerification() {
  const id = $("sdk-dialog").dataset.agentId;
  action(async () => {
    const result = $("sdk-result");
    const link = $("sdk-trace-link");
    result.textContent = "正在查询 Collector 已收到的 SDK Trace…";
    link.hidden = true;
    try {
      const { items } = await api(`/traces?${query({ agent_id: id, source: "sdk", limit: 1 })}`);
      const latest = items[0];
      if (!latest) {
        result.textContent = "尚未收到此 Agent 的 SDK Trace。运行已埋点的 Agent 后刷新。";
        return;
      }
      result.textContent = `最近收到的 SDK Trace · ${timeLabel(latest.updated_at)} · ${latest.received_span_count} 个 Span · ${traceLabels[latest.collection_status] || latest.collection_status}`;
      link.href = traceHref(latest);
      link.hidden = false;
    } catch (error) {
      result.textContent = "采集状态暂时无法读取。";
      throw error;
    }
  }, { target: "sdk-error" });
}

$("sdk-refresh").addEventListener("click", refreshSdkVerification);
$("sdk-trace-link").addEventListener("click", () => $("sdk-dialog").close());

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
  element.hidden = !run || terminalRun(run);
  if (element.hidden) return;
  const current = run.current_case_id
    ? ` · ${run.current_case_id} · 第 ${run.current_repeat_index + 1} 次` : "";
  const elapsed = run.started_at ? Math.max(0, Math.floor((Date.now() - Date.parse(run.started_at)) / 1000)) : 0;
  const progress = run.progress;
  const counts = progress
    ? `${progress.total} 次执行 · 排队 ${progress.queued} · 执行 ${progress.executing} · 评测 ${progress.evaluating} · 完成 ${progress.completed} · 失败 ${progress.failed}`
    : `${run.finished_cases} / ${run.total_cases} 次执行`;
  const cases = run.total_suite_cases ? `${run.total_suite_cases} 道用例 · ` : "";
  let status = label(run.status);
  if (run.cancel_requested_at) {
    status = run.current_case_id ? "等待当前轮次结束后取消" : "取消请求已受理";
  }
  element.textContent = `${run.agent?.name || label(run.mode)} · ${status} · ${cases}${counts} · ${elapsed} 秒${current}`;
}

async function refreshCancellation(runId) {
  const deadline = Date.now() + 120000;
  while (state.run?.run_id === runId && state.run.status === "running" && Date.now() < deadline) {
    await new Promise(resolve => setTimeout(resolve, 1000));
    if (state.run?.run_id !== runId || terminalRun(state.run)) break;
    const latest = await api(`/runs/${escId(runId)}`);
    if (state.run?.run_id === runId && (latest.event_cursor ?? 0) >= (state.run.event_cursor ?? 0)) {
      state.run = latest;
      renderResults();
    }
  }
}

$("run-cancel").addEventListener("click", async () => {
  const run = state.run;
  if (!canCancelRun(run) || state.cancellingRun || run.cancel_requested_at) return;
  state.cancellingRun = true;
  $("run-cancel").disabled = true;
  try {
    const cancelled = await api("/runs/" + escId(run.run_id) + "/cancel", { allow_running: true });
    if (state.run?.run_id === run.run_id && (cancelled.event_cursor ?? 0) >= (state.run.event_cursor ?? 0)) {
      state.run = cancelled;
      renderResults();
    }
    if (!terminalRun(cancelled)) await refreshCancellation(run.run_id);
    await loadHistory();
    renderHistory();
  } catch (error) {
    showError(error);
  } finally {
    state.cancellingRun = false;
    renderResults();
  }
});

function renderAgentEvidence(report) {
  $("agent-evidence").hidden = !report?.agent;
  if (!report?.agent) return;
  const { unobservable_attempts: gaps = {}, total_attempts: total, execution = {}, http_elapsed_ms: http } = report.summary || {};
  const evidence = { input_output: "输入输出", trace: "Trace", token_usage: "Token",
    business_state: "业务状态", artifacts: "产物", cost: "成本" };
  const rows = Object.entries(evidence).filter(([key]) => Object.hasOwn(gaps, key)).map(([key, title]) =>
    `<div><strong>${title}</strong><span>${total - gaps[key]} / ${total} 次有证据</span></div>`);
  if (http) rows.unshift(`<div><strong>HTTP 总耗时</strong><span>${e(http.total ?? "—")} ms</span></div>`);
  rows.unshift(`<div><strong>外部执行</strong><span>完成 ${execution.completed} · 失败 ${execution.failed}</span></div>`);
  $("agent-evidence-rows").innerHTML = rows.join("");
}

function runSuites() {
  return state.suites.filter((suite) => state.runForm?.publishedOnly ? suite.lifecycle === "published" : suite.lifecycle !== "draft");
}

function syncSuiteVersions(preferred) {
  const id = $("run-suite-id").value;
  const versions = runSuites().filter((suite) => suite.suite_id === id);
  $("run-suite-version").innerHTML = versions.map((suite) =>
    `<option value="${e(suite.suite_version)}">v${e(suite.suite_version)}</option>`).join("");
  if (versions.some((suite) => suite.suite_version === preferred)) $("run-suite-version").value = preferred;
}

function renderAgentVersions(agent, preferred) {
  $("run-agent-version").innerHTML = (agent?.versions ?? []).map(({ config_version }) =>
    `<option value="${e(config_version)}">v${e(config_version)}</option>`).join("");
  if (agent?.versions.some((item) => item.config_version === preferred)) $("run-agent-version").value = preferred;
}

function syncRunInputs() {
  const normal = !state.runForm.report;
  const external = normal && $("run-mode").value === "external_http";
  const chooseSuite = normal && (external || state.runForm.publishedOnly || !state.runForm.suite);
  $("run-external").hidden = !external;
  $("run-environment").disabled = !external;
  $("run-suite-fields").hidden = !chooseSuite;
  $("run-file-fields").hidden = external;
  $("run-suite").hidden = chooseSuite;
  $("run-file").required = normal && !external;
  for (const id of ["run-agent", "run-agent-version"]) $(id).required = external;
  for (const id of ["run-suite-id", "run-suite-version"]) $(id).required = chooseSuite;
}

function getRunSuite() {
  return $("run-suite-fields").hidden ? state.runForm.suite : {
    suite_id: $("run-suite-id").value, suite_version: $("run-suite-version").value,
  };
}

function showRunPreview(preview) {
  if (!preview) { $("run-suite-preview").textContent = "请先导入或选择一个套题。"; return; }
  const cases = preview.cases.filter(c=>c.enabled !== false);
  const declared = new Set(cases.flatMap(c=>c.checks.filter(check=>check.applicable !== false).map(check=>check.dimension)));
  $("run-suite-preview").innerHTML = `<strong>${cases.length} 道启用 Case · ${cases.length * Number($("run-repeat").value || 1)} 次执行</strong><p>已声明适用维度：${e([...declared].map(key=>dimensions[key] || key).join("、") || "无")}</p><p class="subtle">维度已声明不代表一定存在证据。</p>`;
}

async function publishedEvaluatorVersions() {
  const data = await api("/evaluator-center/versions?status=published");
  return data.items.filter(row => row.status === "published");
}

async function loadRunOptions(preferred = $("run-agent-version").value) {
  const form = state.runForm;
  const request = form.optionsRequest = Symbol();
  const selected = form.report ? null : getRunSuite();
  const agentId = !form.report && $("run-mode").value === "external_http" && $("run-agent").value;
  const isCurrent = () => state.runForm === form && form.optionsRequest === request && $("run-dialog").open;
  form.loading = true;
  $("run-submit").disabled = true;
  $("run-error").hidden = true;
  try {
    const [agent, preview, evaluators] = await Promise.all([
      agentId ? agentDetail(agentId) : null,
      selected?.suite_id && selected.suite_version
        ? api(`/suites/${escId(selected.suite_id)}/versions/${escId(selected.suite_version)}/preview`) : null,
      publishedEvaluatorVersions(),
    ]);
    if (!isCurrent()) return;
    if (!form.report) renderAgentVersions(agent, $("run-agent-version").value || preferred);
    const evaluatorSelect = $("run-evaluator-version");
    const existingEvaluator = evaluatorSelect.value;
    const defaultLabel = form.report ? "沿用来源运行的评测标准" : "使用评测集内的标准";
    evaluatorSelect.replaceChildren(new Option(defaultLabel, ""),
      ...evaluators.map((row) => new Option(`${row.title} / v${row.version}`, row.version_id)));
    if (evaluators.some(row => row.version_id === existingEvaluator)) evaluatorSelect.value = existingEvaluator;
    form.preview = preview;
    if (!form.report) showRunPreview(preview);
  } catch (error) {
    if (isCurrent()) showError(error, "run-error");
  } finally {
    if (isCurrent()) {
      form.loading = false;
      $("run-submit").disabled = state.busy || (!form.report && !runSuites().length);
    }
  }
}

$("run-agent").addEventListener("change", () => {
  $("run-agent-version").replaceChildren();
  loadRunOptions();
});
$("run-suite-id").addEventListener("change", () => { syncSuiteVersions(); loadRunOptions(); });
$("run-suite-version").addEventListener("change", () => loadRunOptions());
$("run-repeat").addEventListener("change", () => showRunPreview(state.runForm?.preview));
$("run-evaluator-version").addEventListener("change", () => {
  $("run-scoring-field").hidden = !state.runForm.report || Boolean($("run-evaluator-version").value);
});
$("run-import-suite").addEventListener("click", () => { $("run-dialog").close(); openImport(null,true); });
$("run-mode").addEventListener("change", () => {
  syncRunInputs();
  const preferred = state.selectedAgent?.id === $("run-agent").value ? state.selectedAgent.version : undefined;
  loadRunOptions(preferred);
});

function syncJudgeOptions() {
  const enabled = $("run-judge").checked;
  $("run-model-field").hidden = !enabled;
  $("run-judge-help").hidden = !enabled;
}

function openRunForm(report = null, mode = "records", published = null) {
  const selected = published || (state.suite?.lifecycle !== "draft" ? state.suite : null);
  if (!selected && !report) mode = "external_http";
  state.runForm = { report, suite: selected, publishedOnly: !!published, key: null, digest: null };
  $("run-form").reset();
  $("run-inputs").hidden = !!report;
  $("run-mode").value = mode;
  $("run-import-suite").hidden = !!published;
  const suites = Array.from(new Map(runSuites().map((suite) => [suite.suite_id, suite.title])));
  $("run-suite-id").innerHTML = suites.map(([id, title]) =>
    `<option value="${e(id)}">${e(title)}</option>`).join("");
  if (selected) $("run-suite-id").value = selected.suite_id;
  syncSuiteVersions(selected?.suite_version);
  $("run-agent").innerHTML = state.agents.map((agent) =>
    `<option value="${e(agent.agent_id)}">${e(agent.name)} (${e(label(agent.adapter_type))})</option>`).join("")
    || '<option value="">请先注册 Agent</option>';
  if (state.agents.some((agent) => agent.agent_id === state.selectedAgent?.id)) {
    $("run-agent").value = state.selectedAgent.id;
  }
  $("run-agent-version").replaceChildren();
  syncRunInputs();
  $("run-evaluator-version").replaceChildren(new Option(report ? "沿用来源运行的评测标准" : "使用评测集内的标准", ""));
  $("run-scoring-field").hidden = !report;
  $("run-error").hidden = true;
  $("run-title").textContent = report ? "重新评分" : "开始评测";
  $("run-submit").textContent = report ? "重新评分" : "开始评测";
  $("run-suite").textContent = report ? "来源运行 " + short(report.run_id)
    : selected ? selected.title + " v" + selected.suite_version : "尚未选择测试集";
  syncJudgeOptions();
  $("run-dialog").showModal();
  loadRunOptions(state.selectedAgent?.version);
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
    const evaluator = $("run-evaluator-version").value;
    const payload = { judge_profile: judge ? "llm" : "off" };
    if (judge && model) payload.judge_model = model;
    if (evaluator) payload.evaluator_version_id = evaluator;
    let path = context.publishedOnly ? "/case-center/runs" : "/runs";
    if (context.report) {
      path += "/" + escId(context.report.run_id) + "/rescore";
      if (context.traceSnapshots) payload.trace_snapshots = context.traceSnapshots;
      const value = evaluator ? "" : $("run-scoring").value.trim();
      if (value) {
        try { payload.scoring = JSON.parse(value); }
        catch { throw new RequestError("评分标准改动必须为合法 JSON。"); }
      }
    } else if ($("run-mode").value === "external_http") {
      Object.assign(payload, { mode: "external_http", agent_id: $("run-agent").value,
        agent_config_version: $("run-agent-version").value, suite_id: $("run-suite-id").value,
        suite_version: $("run-suite-version").value, repeat_count: Number($("run-repeat").value) });
      if ($("run-environment").value.trim()) payload.environment_id = $("run-environment").value.trim();
    } else {
      const suite = getRunSuite();
      if (!suite?.suite_id || !suite.suite_version) throw new RequestError("请先选择评测集版本。");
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
        if (Object.hasOwn(parsed, "suite_id") && parsed.suite_id !== suite.suite_id
            || Object.hasOwn(parsed, "suite_version") && parsed.suite_version !== suite.suite_version) {
          throw new RequestError("文件中的测试集或版本与所选版本不一致。");
        }
        if (mode === "records" && parsed.rule_version_id != null) payload.rule_version_id = parsed.rule_version_id;
      }
      Object.assign(payload, { suite_id: suite.suite_id, suite_version: suite.suite_version,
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

function linkedRun() {
  const [view, search] = location.hash.slice(1).split("?");
  if (view !== "workbench") return null;
  const params = new URLSearchParams(search);
  const runId = params.get("run_id");
  return runId ? { runId, caseId: params.get("case_id"), trialId: params.get("trial_id") } : null;
}

let lastRunRoute = null;
let lastAgentRoute = null;

function openLinkedRun() {
  if (state.busy) return;
  const target = linkedRun();
  const route = target ? location.hash : null;
  if (route === lastRunRoute) return;
  lastRunRoute = route;
  if (!target || (!target.caseId && state.run?.run_id === target.runId)) return;
  void action(async () => {
    await viewRun(target.runId, target);
    state.comparison = null;
    await compareCandidate();
  }, { progress: "正在读取运行…", focus: target.caseId ? "evidence-title" : "results-title", retry: true });
}

function openLinkedAgent() {
  const [view, search] = location.hash.slice(1).split("?");
  const agentId = view === "agents" ? new URLSearchParams(search).get("agent_id") : null;
  if (!agentId) {
    lastAgentRoute = null;
    return;
  }
  if (state.busy || lastAgentRoute === location.hash || !state.agents.some((row) => row.agent_id === agentId)) return;
  lastAgentRoute = location.hash;
  openAgentEditor(agentId);
}

function fromHash() {
  const view = location.hash.slice(1).split("?")[0];
  if (Object.hasOwn(views, view)) state.view = view;
  else if (!view) state.view = "workbench";
  renderNavigation();
  openLinkedAgent();
  openLinkedRun();
}

for (const dialog of document.querySelectorAll("dialog")) {
  dialog.addEventListener("cancel", (event) => {
    if (state.busy) event.preventDefault();
  });
}
window.addEventListener("hashchange", fromHash);
window.addEventListener("popstate", fromHash);
window.addEventListener("project-b-ready", openLinkedRun);
window.addEventListener("project-b-ready", openLinkedAgent);
window.addEventListener("DOMContentLoaded", async () => {
  state.view = Object.hasOwn(views, location.hash.slice(1).split("?")[0]) ? location.hash.slice(1).split("?")[0] : "workbench";
  await action(loadInitial, { retry: true });
});
