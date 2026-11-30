
"use strict";

const $ = (id) => document.getElementById(id);
const prefix = "/api/v1";
const pageSize = 15;
const mockRule = "写产品参数前核对本次召回的资料版本，资料不支持时省略该参数。";
const labels = {
  pass: "通过", fail: "失败", unknown: "证据不足", na: "不适用",
  queued: "待执行", running: "运行中", completed: "已完成", failed: "执行失败",
  active: "已生效", candidate: "候选", archived: "已归档", inconclusive: "无法确认",
  mock: "Mock", offline: "离线样本", article: "图文", video: "视频",
};
const views = {
  workbench: ["自进化评测工作台", "运行套题、核对失败证据，再用回归结果验证修正规则。"],
  history: ["运行历史", "按套题查看每次评测使用的规则与执行状态。"],
  versions: ["规则版本", "查看当前生效版本、候选规则及其验证依据。"],
};
const dimensions = {
  result: "结果", retrieval: "检索", evidence: "证据", process: "流程",
  reliability: "可靠性", efficiency: "效率", security: "权限",
};
const state = {
  view: "workbench", suites: [], suite: null, cases: [], active: null, candidate: null, candidates: [],
  runs: [], history: null, versions: null, version: null, historyOffset: 0, versionOffset: 0,
  report: null, run: null, detail: null, reference: null, comparison: null, busy: false,
  teaching: null, activation: null, imported: null,
};
let retryAction = null;

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[character]);
}

const e = escapeHtml;
const escId = encodeURIComponent;
const short = (id) => id ? id.slice(0, 8) : "—";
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

async function api(path, payload, key) {
  const options = { signal: AbortSignal.timeout(10000) };
  if (payload !== undefined) {
    options.method = "POST";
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
  if (target) {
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
  for (const link of document.querySelectorAll("[data-view]")) {
    const selected = link.dataset.view === state.view;
    if (selected) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
    $(`view-${link.dataset.view}`).hidden = !selected;
  }
}

function syncControls() {
  const { busy, suite, active } = state;
  const runnable = suite?.suite_id === "article-smoke" || suite?.suite_id === "video-smoke";
  $("suite-select").disabled = busy || !state.suites.length;
  $("import-open").disabled = busy || !suite;
  $("run-active").disabled = busy || !active || !runnable;
  $("run-active").hidden = !!suite && !runnable;
  $("compare-submit").disabled = busy || state.runs.length < 2;
  $("retry").disabled = busy;
  for (const control of document.querySelectorAll("dialog button, dialog textarea, dialog input")) {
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
  const filters = { suite_id: state.suite.suite_id, offset: state.historyOffset, limit: pageSize };
  if ($("history-filter").value) filters.status = $("history-filter").value;
  state.history = await api(`/runs?${query(filters)}`);
}

async function loadRuns() {
  const filters = { suite_id: state.suite.suite_id, status: "completed", limit: 100 };
  const [recent] = await Promise.all([api(`/runs?${query(filters)}`), loadHistory()]);
  state.runs = recent.items.filter((run) => run.suite_version === state.suite.suite_version);
}

async function loadVersions(chosen = state.version?.id) {
  const filters = { workflow: state.suite.workflow, offset: state.versionOffset, limit: pageSize };
  const versions = await api(`/rule-versions?${query(filters)}`);
  const selected = versions.items.find((item) => item.id === chosen) || versions.items[0];
  state.version = selected ? await api(`/rule-versions/${escId(selected.id)}`) : null;
  state.versions = versions;
}

async function selectSuite(suite, loadLatest = true) {
  Object.assign(state, { suite, cases: [], run: null, report: null, detail: null, reference: null,
    active: null, candidate: null, comparison: null, candidates: [], runs: [],
    history: null, versions: null, version: null, historyOffset: 0, versionOffset: 0 });
  $("history-filter").value = "";
  $("compare-baseline").replaceChildren();
  $("compare-candidate").replaceChildren();
  const cases = await api(`/suites/${escId(suite.suite_id)}/versions/${escId(suite.suite_version)}/cases?limit=100`);
  state.cases = cases.items;
  await Promise.all([loadRules(), loadRuns(), loadVersions()]);
  if (loadLatest && state.runs[0]) {
    await viewRun(state.runs[0].run_id);
    if (state.candidate && state.report?.rule_version_id === state.candidate.id) await compareCandidate();
  }
}

async function loadInitial() {
  try {
    state.suites = (await api("/suites?limit=100")).items;
    if (!state.suites.length) throw new RequestError("当前没有可运行的测试套题。");
    await selectSuite(state.suites.find((item) => item.workflow === "article") || state.suites[0]);
    statusConnection("online", "本地服务已连接");
  } catch (error) {
    statusConnection("offline", "读取服务失败");
    throw error;
  }
}

function caseStatus(row) {
  if (!row?.checks.length) return "pending";
  return ["fail", "unknown", "pass", "na"].find((key) => row.checks.some((check) => check.status === key)) || "na";
}

const failedCheck = (detail) => detail?.checks.find((check) => check.status === "fail");
function canTeach(detail) {
  return state.report?.mode === "mock" && state.report.rule_version_id === state.active?.id && !!failedCheck(detail);
}

function renderWorkflow() {
  if (!state.suite) return;
  $("workflow-scope").textContent = `${label(state.suite.workflow)}工作流 · 套题 v${state.suite.suite_version}`;
  const offline = state.suite.workflow === "video";
  const workflow = offline ? [
    ["读取样本", "固定视频证据"], ["执行评测", "检查片段与产物"], ["核对证据", "查看结论与轨迹"],
  ] : [
    ["运行基线", "使用当前生效版本"], ["补教规则", "从失败检查项创建候选"],
    ["对比回归", "用同一套题验证修正"], ["确认启用", "后续任务加载新的生效版本"],
  ];
  let progress = 0;
  if (offline) progress = state.report ? 2 : state.run ? 1 : 0;
  else if (state.candidate) progress = state.comparison?.result.gate === "pass" ? 3 : 2;
  else if (state.report?.cases.some(canTeach)) progress = 1;
  else if (state.active?.validation_run_id) progress = 4;
  $("workflow-steps").dataset.mode = offline ? "offline" : "mock";
  $("workflow-steps").innerHTML = workflow.map(([name, hint], index) => `
    <li ${index === progress ? 'aria-current="step"' : ""} data-done="${index < progress}">
      <span class="step-marker" aria-hidden="true">${index < progress ? "✓" : index + 1}</span>
      <div><strong>${name}</strong><small>${hint}</small></div>
    </li>`).join("");
}

function renderResults() {
  const { report, run, cases, detail } = state;
  $("results-meta").textContent = run
    ? `${label(run.mode)} · ${run.rule_version_id} · ${short(run.run_id)}`
    : state.suite ? `${state.suite.title} · ${state.suite.case_count} 道用例` : "正在读取套题…";
  const reportLink = $("report-link");
  reportLink.hidden = !report;
  if (report) reportLink.href = `${prefix}/runs/${escId(report.run_id)}/report?format=html`;
  $("summary").hidden = !report;
  $("dimension-panel").hidden = !report;
  if (report) {
    $("dimension-rows").innerHTML = Object.entries(dimensions).map(([key, title]) => {
      const counts = report.summary.dimensions[key];
      return `<div><strong>${title}</strong><span>${["pass", "fail", "unknown", "na"]
        .filter((status) => counts[status] > 0)
        .map((status) => badge(status, `${label(status)} ${counts[status]}`)).join("")}</span></div>`;
    }).join("");
    const { checks, pass_rate, decidable_coverage } = report.summary;
    $("summary").innerHTML = ["pass", "fail", "unknown", "na"].map((key) =>
      badge(key, `${label(key)} ${checks[key]}`)).join("") +
      `<span class="subtle">通过率 ${percent(pass_rate)} · 覆盖率 ${percent(decidable_coverage)}</span>`;
  }
  $("case-rows").innerHTML = cases.map((item) => {
    const row = report?.cases.find((entry) => entry.case_id === item.case_id);
    const check = failedCheck(row) || row?.checks.find((entry) => entry.status === "unknown");
    return `<tr class="${detail?.case_id === item.case_id ? "row-selected" : ""}">
      <td><span class="row-title">${e(item.title)}</span><code class="row-meta">${e(item.case_id)}</code></td>
      <td>${row ? badge(caseStatus(row)) : badge("na", "待运行")}</td>
      <td class="row-reason">${check ? e(check.criterion) : row ? "—" : e(item.input_ref)}</td>
      <td><button class="text-button" type="button" data-action="${row ? "case" : "spec"}"
        data-id="${e(item.case_id)}">${row ? "查看证据" : "查看标准"}<span class="sr-only"> · ${e(item.title)}</span></button></td>
    </tr>`;
  }).join("") || `<tr><td class="empty-cell" colspan="4">套题尚未加载。</td></tr>`;
  $("results-note").hidden = !!report;
  $("results-note").textContent = run?.status === "failed"
    ? run.error?.message || "这次运行失败。"
    : "执行套题后可查看每个检查项的判定和证据。";
}

function resolveReference(row, reference) {
  if (reference.startsWith("trace:")) return row.trace?.find((event) => event.id === reference.slice(6));
  const parts = reference.match(/[^.[\]]+/g) || [];
  return parts.reduce((value, key) => value != null && Object.hasOwn(value, key) ? value[key] : undefined, row);
}

function renderEvidence() {
  const { detail, reference, report } = state;
  $("evidence-panel").hidden = !detail;
  if (!detail) return;
  const evaluated = Object.hasOwn(detail, "source_task_id");
  $("evidence-title").textContent = evaluated ? "检查与证据" : "评判标准";
  $("evidence-meta").textContent = evaluated
    ? `${titleFor(detail.case_id)} · 任务 ${short(detail.source_task_id)}` : titleFor(detail.case_id);
  const checks = detail.checks.map((check) => `
    <li><div class="check-header"><h3>${e(check.criterion)}</h3>
      ${evaluated ? badge(check.status) : ""}
      <span class="subtle">${e(dimensions[check.dimension] || check.dimension)}${check.required ? " · 必测" : ""}</span>
      ${evaluated && check.status === "fail" && canTeach(detail) ? `<button class="text-button" type="button"
        data-action="teach" data-id="${e(check.check_id)}">以此补教</button>` : ""}
    </div>
    ${check.reason ? `<p>${e(check.reason)}</p>` : ""}
    ${check.evidence_refs?.length ? `<div class="evidence-refs">${check.evidence_refs.map((ref) =>
      `<button type="button" data-action="reference" data-id="${e(ref)}">${e(ref)}</button>`).join("")}</div>` : ""}</li>`).join("");
  const data = evaluated
    ? Object.fromEntries(["output", "trace", "metrics", "artifacts", "error"].map((key) => [key, detail[key]])) : detail.expected;
  const location = reference && evaluated ? resolveReference(detail, reference) : undefined;
  const source = report && evaluated ? `<p class="panel-note">规则 ${e(detail.applied_rule_version_id)} · 环境 ${e(detail.environment_id)}</p>` : "";
  $("evidence-content").innerHTML = `<ul class="check-list">${checks}</ul>
    <details class="payload-details" ${reference ? "open" : ""}>
      <summary>${evaluated ? "执行记录 JSON" : "用例预期 JSON"}</summary>
      ${reference ? `<div class="ref-target" tabindex="-1"><code>${e(reference)}</code><pre class="json-display">${
        e(location === undefined ? "该记录中没有对应值。" : JSON.stringify(location, null, 2))}</pre></div>` : ""}
      <pre class="json-display">${e(JSON.stringify(data, null, 2))}</pre>
    </details>${source}`;
}

function setRunOptions(id) {
  const select = $(id);
  const selected = select.value;
  select.innerHTML = '<option value="">选择运行</option>' + state.runs.map((row) =>
    `<option value="${e(row.run_id)}">${e(row.rule_version_id)} / ${e(short(row.run_id))} / ${e(label(row.mode))}</option>`
  ).join("");
  if (state.runs.some((row) => row.run_id === selected)) select.value = selected;
}

function renderRules() {
  const { active, candidate, candidates, report } = state;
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
      ${state.suite.suite_id === "article-smoke" ? `<button type="button" class="button primary full"
        data-action="run-candidate">运行候选 Mock</button>` : ""}
    </div>`;
  } else if (report?.cases.some(canTeach)) {
    content += `<button type="button" class="button secondary full" data-action="teach-first">从失败项补教</button>`;
  } else if (state.suite?.workflow === "article" && !report) {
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
  const allowed = result.gate === "pass" && candidate.status === "candidate" && candidate.parent_id === state.active?.id;
  const title = result.gate === "pass" ? "回归通过" : result.gate === "fail" ? "回归未通过" : "证据无法确认";
  const changes = result.changes.map((change) => `<div class="change-item">
    <strong>${e(titleFor(change.case_id))}</strong><code>${e(change.check_id)}</code>
    <div class="status-transition">${badge(change.before)} <span aria-label="变为">→</span> ${badge(change.after)}</div>
  </div>`).join("");
  const notes = result.reasons.length
    ? `<ul class="gate-reasons">${result.reasons.map((item) => `<li>${e(item)}</li>`).join("")}</ul>`
    : `<p class="subtle">来源题修复，独立保护题通过，必测项无新增退化。</p>`;
  $("comparison-content").innerHTML = `<div class="gate-header">${badge(result.gate, title)}<code>${e(candidate.id)}</code></div>
    <p class="subtle">基线 ${e(short(result.baseline_run_id))} · 候选 ${e(short(result.candidate_run_id))}</p>
    ${notes}<div class="change-list">${changes}</div>
    ${allowed ? '<button class="button primary full" type="button" data-action="activate">启用候选</button>'
      : candidate.id === state.active?.id && result.gate === "pass" ? badge("active") : ""}`;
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
    <td><code>${e(run.rule_version_id)}</code></td><td>${e(label(run.mode))}</td>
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
    `<option value="${e(suiteKey(suite))}">${e(label(suite.workflow))} / ${e(suite.title)}</option>`).join("") ||
    "<option>暂无套题</option>";
  if (state.suite) $("suite-select").value = suiteKey(state.suite);
  $("run-label").textContent = state.suite?.workflow === "video" ? "运行视频离线样本" : "运行图文 Mock";
  renderWorkflow();
  renderResults();
  renderEvidence();
  renderRules();
  renderComparison();
  renderHistory();
  renderVersions();
  syncControls();
}


async function viewRun(runId) {
  const run = await api(`/runs/${escId(runId)}`);
  if (run.suite_id !== state.suite?.suite_id || run.suite_version !== state.suite?.suite_version) {
    const suite = state.suites.find((item) => item.suite_id === run.suite_id && item.suite_version === run.suite_version);
    if (!suite) throw new RequestError("此运行的套题版本当前不可用。");
    await selectSuite(suite, false);
  }
  const report = run.status === "completed" ? await api(`/runs/${escId(runId)}/report`) : null;
  Object.assign(state, { run, report, detail: report?.cases.find(failedCheck) || null, reference: null });
}

async function compareRuns(baselineId, candidateId) {
  const [result, run] = await Promise.all([
    api(`/comparisons?${query({ baseline_run_id: baselineId, candidate_run_id: candidateId })}`),
    api(`/runs/${escId(candidateId)}`),
  ]);
  const version = await api(`/rule-versions/${escId(run.rule_version_id)}`);
  state.comparison = { result, candidate: version };
}

async function compareCandidate() {
  const { candidate, report } = state;
  if (candidate?.source && report?.rule_version_id === candidate.id) {
    await compareRuns(candidate.source.run_id, report.run_id);
  }
}

async function followRun(job) {
  const deadline = Date.now() + 35000;
  while (Date.now() < deadline) {
    const status = await api(`/runs/${escId(job.run_id)}`);
    if (["completed", "failed"].includes(status.status)) {
      await viewRun(job.run_id);
      await Promise.all([loadRuns(), loadRules()]);
      if (status.status === "failed") throw new RequestError(status.error?.message || "运行执行失败。");
      await compareCandidate();
      return;
    }
    setNotice(`评测进行中 · ${status.finished_cases} / ${status.total_cases} 道用例`);
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
  throw new RequestError("运行尚未完成。重试可继续查询同一次运行。");
}

function submissionJob(prepare) {
  const key = crypto.randomUUID();
  let payload = null;
  let job = null;
  return async () => {
    payload ??= await prepare();
    job ??= await api("/runs", payload, key);
    await followRun(job);
  };
}

function runSuite(version) {
  const { suite } = state;
  const base = { suite_id: suite.suite_id, suite_version: suite.suite_version, rule_version_id: version.id };
  const prepare = suite.suite_id === "video-smoke"
    ? () => ({ ...base, mode: "offline", fixture_id: "demo", judge_profile: "off" })
    : () => api("/mock/article-records", base);
  const submit = submissionJob(prepare);
  return action(async () => {
    state.comparison = null;
    await submit();
    navigate("workbench");
  }, { progress: `正在运行 ${version.id}…`, success: `评测完成 · ${version.id}`, retry: true,
    focus: version.id === state.candidate?.id ? "comparison-title" : null });
}

function showTeach(check, detail) {
  state.teaching = { parent: state.active.id, source: {
    run_id: state.report.run_id, case_id: detail.case_id, check_id: check.check_id,
  }, previous: null, key: null };
  $("teach-source").textContent = `${titleFor(detail.case_id)} / ${check.criterion}`;
  $("teach-text").value = "";
  $("teach-error").hidden = true;
  $("mock-rule-help").hidden = state.suite.suite_id !== "article-smoke";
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

function openImport() {
  state.imported = null;
  $("import-form").reset();
  $("import-preview").hidden = true;
  $("import-error").hidden = true;
  syncControls();
  $("import-dialog").showModal();
}

async function readImport() {
  const file = $("import-file").files[0];
  state.imported = null;
  $("import-preview").hidden = true;
  await action(async () => {
    if (!file) return;
    if (file.size > 1024 * 1024) throw new RequestError("文件超过 1 MiB，请缩减执行记录。");
    let payload;
    try {
      payload = JSON.parse((await file.text()).replace(/^\uFEFF/, ""));
    } catch {
      throw new RequestError("无法读取 JSON 文件，请检查文件格式。");
    }
    if (!payload || payload.mode !== "mock" || !Array.isArray(payload.records)) {
      throw new RequestError("请选择包含 records 的 Mock 评测提交 JSON。");
    }
    const suite = state.suites.find((item) => item.suite_id === payload.suite_id && item.suite_version === payload.suite_version);
    if (!suite || typeof payload.rule_version_id !== "string") {
      throw new RequestError("文件必须包含已登记的套题版本和实际规则版本。");
    }
    state.imported = { submit: submissionJob(() => payload), suite };
    $("import-preview").textContent = `${suite.title} · ${payload.rule_version_id} · ${payload.records.length} 条记录`;
    $("import-preview").hidden = false;
  }, { target: "import-error" });
}

$("suite-select").addEventListener("change", (event) => {
  const suite = state.suites.find((item) => suiteKey(item) === event.target.value);
  if (suite) action(() => selectSuite(suite), { progress: "正在读取套题…", retry: true });
});
$("run-active").addEventListener("click", () => runSuite(state.active));
$("import-open").addEventListener("click", openImport);
$("import-file").addEventListener("change", readImport);
$("retry").addEventListener("click", () => retryAction?.());
$("fill-rule").addEventListener("click", () => {
  $("teach-text").value = mockRule;
  $("teach-text").focus();
});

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
  const { suite, submit } = state.imported;
  action(async () => {
    if (suiteKey(suite) !== suiteKey(state.suite)) await selectSuite(suite, false);
    state.comparison = null;
    await submit();
    $("import-dialog").close();
    navigate("workbench");
  }, { target: "import-error", success: "导入的记录已完成评测。" });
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
    if (state.comparison?.candidate.id === version) state.comparison.candidate.status = "active";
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
  if (kind === "run-candidate") runSuite(state.candidate);
  if (kind === "activate") showActivation();
  if (kind === "teach") showTeach(state.detail.checks.find((check) => check.check_id === id), state.detail);
  if (kind === "teach-first") {
    const detail = state.report.cases.find(canTeach);
    showTeach(failedCheck(detail), detail);
  }
  if (kind === "reference") {
    state.reference = id;
    renderEvidence();
    const focused = $("evidence-content").querySelector(".ref-target");
    focused.focus({ preventScroll: true });
    focused.scrollIntoView({ block: "nearest" });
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
      state.reference = null;
    }, { retry: true, focus: "evidence-title" });
  }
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
