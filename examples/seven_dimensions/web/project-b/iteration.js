"use strict";

// Independent view: calls existing workbench transport, does not mutate Agent configs.
const iterationState = {active: false, kind: "", status: "", offset: 0, selected: null, runs: [], versions: [], epoch: 0, busy: false};

const iterationStatus = {draft: "待回归", compared: "待审核", approved: "已确认", rejected: "已驳回"};
const iterationGate = {pass: "回归通过", fail: "回归失败", inconclusive: "无法确认", reviewable: "同证据校准待确认"};
const iterationKind = {agent: "Agent 迭代", evaluator: "评测标准迭代"};

function iterationVersion(version) {
  if (!version) return "—";
  if (version.agent_id) return version.agent_id + " / v" + version.config_version;
  return "评分 " + short(version.evaluator_version_id || version.scoring_revision || version.id) + " / " + (version.judge_profile || "—");
}

function iterationRunOptions(exclude, selected) {
  return '<option value="">选择已完成的运行</option>' + iterationState.runs.filter(run => run.run_id !== exclude)
    .map(run => `<option value="${e(run.run_id)}" ${run.run_id === selected ? "selected" : ""}>${e(run.suite_title || run.suite_id)} · ${e(label(run.mode))} · ${e(run.agent ? run.agent.agent_id + " v" + run.agent.config_version : short(run.scoring_revision))} · ${e(short(run.run_id))}</option>`).join("");
}

function iterationError(error) {
  const output = $("iteration-message");
  if (output) {
    output.hidden = false;
    output.textContent = [error.message, ...(error.reasons || [])].join(" ");
  }
}

function iterationShell() {
  const root = $("iteration-center-root");
  if (!root || root.dataset.ready) return;
  root.dataset.ready = "true";
  root.innerHTML = `
    <div class="iteration-layout">
      <section class="panel iteration-panel">
        <header class="panel-heading"><h2>迭代方案</h2><button class="button secondary" type="button" id="iteration-reload">刷新</button></header>
        <div class="iteration-controls">
          <label>闭环<select id="iteration-filter-kind"><option value="">全部</option><option value="agent">Agent 迭代</option><option value="evaluator">评分迭代</option></select></label>
          <label>状态<select id="iteration-filter-status"><option value="">全部</option><option value="draft">待回归</option><option value="compared">待审核</option><option value="approved">已确认</option><option value="rejected">已驳回</option></select></label>
        </div>
        <div id="iteration-list"></div>
        <div class="iteration-controls"><button type="button" class="button secondary" id="iteration-prev">上一页</button><span id="iteration-count"></span><button type="button" class="button secondary" id="iteration-next">下一页</button></div>
        <details id="iteration-create"><summary>新建方案</summary>
          <form id="iteration-create-form" class="iteration-form">
            <label>迭代对象<select name="kind"><option value="agent">Agent</option><option value="evaluator">评测标准</option></select></label>
            <label>标题<input name="title" required maxlength="120" placeholder="修复来源失败 / 校准误判"></label>
            <label>基线运行<select name="baseline_run_id" required></select></label>
            <label>来源 Case ID<input name="case_id" maxlength="128" placeholder="Agent 迭代必填"></label>
            <label>来源检查 ID<input name="check_id" maxlength="128" placeholder="Agent 迭代必填"></label>
            <label>归因 ID（可选，人工引用）<input name="attribution_id" maxlength="128"></label>
            <label>在线归因 ID（可选）<input name="online_attribution_id" maxlength="128"></label>
            <label>基线校准结果 ID（可选）<input name="calibration_id" maxlength="128"></label>
            <label>来源说明<textarea name="note" maxlength="2000" rows="2" placeholder="未绑定基线校准结果时，说明人工校准依据"></textarea></label>
            <label>变更方案<textarea name="change" required maxlength="2000" rows="3" placeholder="描述拟修改的 Prompt、Skill 或评分标准"></textarea></label>
            <label>计划候选版本（可选）<input name="planned_version" maxlength="128" placeholder="Agent 配置版本 / 评分版本指纹"></label>
            <button type="submit" class="button primary">保存方案</button>
          </form>
        </details>
      </section>
      <section class="panel iteration-panel">
        <header class="panel-heading"><h2>回归与审核</h2></header>
        <p class="notice error" id="iteration-message" role="alert" hidden></p>
        <div id="iteration-detail"><p class="subtle">选择一个方案。先在评测工作台创建候选运行，再回到这里绑定证据。</p></div>
      </section>
    </div>`;
  $("iteration-filter-kind").addEventListener("change", event => { iterationState.kind = event.target.value; iterationState.offset = 0; iterationRefresh(); });
  $("iteration-filter-status").addEventListener("change", event => { iterationState.status = event.target.value; iterationState.offset = 0; iterationRefresh(); });
  $("iteration-reload").addEventListener("click", () => iterationRefresh(true));
  $("iteration-prev").addEventListener("click", () => { iterationState.offset = Math.max(0, iterationState.offset - 15); iterationRefresh(); });
  $("iteration-next").addEventListener("click", () => { iterationState.offset += 15; iterationRefresh(); });
  $("iteration-list").addEventListener("click", event => {
    const item = event.target.closest("[data-iteration-item]");
    if (item) iterationSelect(item.dataset.iterationItem);
  });
  $("iteration-create-form").addEventListener("submit", event => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(event.currentTarget));
    const source = {};
    for (const key of ["case_id", "check_id", "attribution_id", "online_attribution_id", "calibration_id", "note"]) {
      if (data[key].trim()) source[key] = data[key].trim();
    }
    const form = event.currentTarget;
    iterationWrite(async () => {
      const body = {kind: data.kind, title: data.title, baseline_run_id: data.baseline_run_id, change: data.change, source};
      if (data.planned_version.trim()) body.planned_version = data.planned_version.trim();
      const row = await api("/iterations", body, crypto.randomUUID());
      form.reset();
      $("iteration-create").open = false;
      iterationState.offset = 0;
      await iterationRefresh();
      iterationRenderDetail(row);
    });
  });
}

async function iterationRefresh(refreshRuns = false) {
  if (!iterationState.active) return;
  const epoch = ++iterationState.epoch;
  try {
    const filters = {offset: iterationState.offset, limit: 15};
    if (iterationState.kind) filters.kind = iterationState.kind;
    if (iterationState.status) filters.status = iterationState.status;
    const [listing, completed, evaluators] = await Promise.all([
      api("/iterations?" + query(filters)),
      refreshRuns || !iterationState.runs.length ? api("/runs?status=completed&limit=100") : null,
      refreshRuns ? api("/evaluator-center/versions?status=draft") : null
    ]);
    if (epoch !== iterationState.epoch || !iterationState.active) return;
    if (completed) iterationState.runs = completed.items;
    if (evaluators) iterationState.versions = evaluators.items;
    const picker = $("iteration-create-form").elements.baseline_run_id;
    const value = picker.value;
    picker.innerHTML = iterationRunOptions(null, value);
    $("iteration-list").innerHTML = listing.items.map(row => `
      <button type="button" class="iteration-item" data-iteration-item="${e(row.iteration_id)}" aria-pressed="${row.iteration_id === iterationState.selected}">
        <strong>${e(row.title)}</strong><span>${e(iterationKind[row.kind])} · ${e(iterationStatus[row.status])}</span>
        <small>${e(iterationVersion(row.baseline_version))} · ${e(timeLabel(row.updated_at))}</small>
      </button>`).join("") || '<p class="subtle">暂无符合条件的方案。</p>';
    $("iteration-count").textContent = listing.total + " 条";
    $("iteration-prev").disabled = iterationState.offset <= 0;
    $("iteration-next").disabled = iterationState.offset + listing.items.length >= listing.total;
    if (refreshRuns && iterationState.selected) await iterationSelect(iterationState.selected);
  } catch (error) { if (epoch === iterationState.epoch) iterationError(error); }
}

async function iterationSelect(identity) {
  iterationState.selected = identity;
  try {
    const row = await api("/iterations/" + escId(identity));
    if (iterationState.active && iterationState.selected === identity) iterationRenderDetail(row);
  } catch (error) { iterationError(error); }
}

function iterationRenderDetail(row) {
  iterationState.selected = row.iteration_id;
  for (const item of $("iteration-list").querySelectorAll("[data-iteration-item]")) item.setAttribute("aria-pressed", String(item.dataset.iterationItem === row.iteration_id));
  const target = $("iteration-detail");
  const comparison = row.comparison;
  const open = row.status === "draft" || row.status === "compared";
  const canApprove = comparison?.gate === (row.kind === "agent" ? "pass" : "reviewable");
  const runLink = id => `<a class="text-link" href="/api/v1/runs/${e(escId(id))}/report?format=html" target="_blank" rel="noopener">查看报告</a>`;
  const sources = Object.entries(row.source).filter(([, value]) => value).map(([key, value]) =>
    `<dt>${e({case_id:"Case",check_id:"检查项",attribution_id:"离线归因",online_attribution_id:"在线归因",calibration_id:"校准引用",note:"来源说明"}[key] || key)}</dt><dd>${e(value)}</dd>`).join("");
  const changes = comparison?.run_comparison?.changes || [];
  const preview = row.events.findLast(event => event.action === "candidate_rescore");
  const percent = value => Number.isFinite(value) ? (value * 100).toFixed(1) + "%" : "未判定";
  const calibrationDetails = (caption, calibration) => calibration
    ? `<p>${caption} · 样本 ${calibration.samples.length} 条 · 人机一致率 ${percent(calibration.human_machine.agreement)} · 校准 ID：${e(calibration.calibration_id)}</p>`
    : "";
  target.innerHTML = `
    <h3>${e(row.title)}</h3>
    <p><strong>${e(iterationKind[row.kind])}</strong> · ${e(iterationStatus[row.status])}</p>
    <dl class="iteration-facts"><dt>基线版本</dt><dd>${e(iterationVersion(row.baseline_version))} · ${runLink(row.baseline_run_id)}</dd>
    <dt>候选版本</dt><dd>${e(iterationVersion(comparison?.candidate_version))} ${row.candidate_run_id ? runLink(row.candidate_run_id) : ""}</dd>
    <dt>计划版本</dt><dd>${e(row.planned_version || "未指定")}</dd>${sources || "<dt>来源</dt><dd>—</dd>"}</dl>
    <h4>变更方案</h4><p class="iteration-note">${e(row.change)}</p>
    ${open && row.kind === "evaluator" ? `<form id="iteration-preview-form" class="iteration-form">
      <label>候选评测器草稿<select name="version_id" required><option value="">选择待试评草稿</option>
      ${iterationState.versions.map(version => `<option value="${e(version.version_id)}" ${version.version_id === row.planned_version ? "selected" : ""}>${e(version.title)} · v${e(version.version)}</option>`).join("")}</select></label>
      <button class="button secondary" type="submit">用原执行记录试评</button></form>
      ${preview ? `<p>最近一次试评：<a href="#workbench?run_id=${e(escId(preview.candidate_run_id))}">${e(short(preview.candidate_run_id))}</a> · 完成后刷新运行，绑定校准结果。</p>` : ""}
    ` : ""}
    ${open ? `<form id="iteration-bind-form" class="iteration-form"><label>候选已完成运行<select name="candidate_run_id" required>${iterationRunOptions(row.baseline_run_id, row.candidate_run_id)}</select></label>${row.kind === "evaluator" ? `<label>候选校准结果 ID<input name="candidate_calibration_id" maxlength="128" value="${e(comparison?.candidate_calibration?.calibration_id || "")}" placeholder="独立评测器版本必填"></label>` : ""}<button class="button secondary" type="submit">绑定并比较</button></form>
      <p class="subtle">Agent 迭代：同一 Agent 的新配置版本、独立执行、固定评分标准。评分迭代：对同源、同证据执行记录重评分。</p>` : ""}
    ${comparison ? `
      <div class="iteration-result" data-gate="${e(comparison.gate)}"><h4>${e(iterationGate[comparison.gate])}</h4>
      <p>${comparison.comparable ? "符合本闭环对比前提。" : "不符合本闭环对比前提，不能作为通过证据。"}</p>
      ${row.kind === "evaluator" ? "<p>这是评分器校准，不代表 Agent 能力提升；审批需人工对照校准样本确认。</p>" : ""}
      ${comparison.reasons.length ? "<ul>" + comparison.reasons.map(reason => `<li>${e(reason)}</li>`).join("") + "</ul>" : ""}
      ${calibrationDetails("基线校准", comparison.baseline_calibration)}
      ${calibrationDetails("候选校准", comparison.candidate_calibration)}
      <p>检查结果变化：${changes.length} 项</p>
      ${changes.length ? `<div class="iteration-scroll"><table><thead><tr><th>Case / 检查</th><th>轮次</th><th>原判定</th><th>新判定</th></tr></thead>
      <tbody>${changes.slice(0, 100).map(change => `<tr><td>${e(change.case_id)} / ${e(change.check_id)}</td><td>${e(change.repeat_index ?? 0)}</td><td>${e(label(change.before) || "—")}</td><td>${e(label(change.after) || "—")}</td></tr>`).join("")}</tbody></table></div>` : ""}
      ${changes.length > 100 ? "<p class='subtle'>仅展示前 100 项变化，完整数据保留在比较记录中。</p>" : ""}
      </div>` : ""}
    ${row.status === "compared" ? `<form id="iteration-review-form" class="iteration-form"><h4>人工审核</h4>
      <label>审核人<input name="reviewer" required maxlength="120"></label>
      <label>审核依据<textarea name="reason" required maxlength="2000" rows="3" placeholder="${row.kind === "evaluator" ? "记录校准样本、人工标准与误判修正依据" : "记录修复及回归依据"}"></textarea></label>
      <div class="iteration-controls"><button class="button primary" value="approve" type="submit" ${canApprove ? "" : "disabled"}>确认候选版本</button><button class="button secondary" value="reject" type="submit">驳回方案</button></div>
      </form>` : ""}
    ${row.review ? `<h4>审核记录</h4><p>${e(row.review.reviewer)} · ${e(timeLabel(row.review.at))}</p><p class="iteration-note">${e(row.review.reason)}</p>` : ""}
    ${row.release ? `<p>评分标准已发布 · ${e(timeLabel(row.release.published_at))}</p>` :
      row.kind === "evaluator" && row.status === "approved" && comparison?.candidate_calibration
        ? '<button type="button" class="button primary" id="iteration-release">发布已审核的评分标准</button>' : ""}
    <details><summary>操作历史（${row.events.length}）</summary><ol>${row.events.map(item => `<li>${e(timeLabel(item.at))} · ${e({created:"创建",candidate_rescore:"草稿试评",compared:"绑定比较",approved:"确认",rejected:"驳回",released:"发布"}[item.action] || item.action)}</li>`).join("")}</ol></details>`;
  $("iteration-preview-form")?.addEventListener("submit", event => {
    event.preventDefault();
    const version_id = new FormData(event.currentTarget).get("version_id");
    iterationWrite(async () => {
      await api("/iterations/" + escId(row.iteration_id) + "/candidate-rescore", {version_id}, crypto.randomUUID());
      await iterationSelect(row.iteration_id);
    });
  });
  $("iteration-release")?.addEventListener("click", () => iterationWrite(async () => {
    const updated = await api("/iterations/" + escId(row.iteration_id) + "/release", {}, crypto.randomUUID());
    iterationRenderDetail(updated);
    await iterationRefresh(true);
  }));
  $("iteration-bind-form")?.addEventListener("submit", event => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const payload = {candidate_run_id: form.get("candidate_run_id")};
    const calibration = form.get("candidate_calibration_id")?.trim();
    if (calibration) payload.candidate_calibration_id = calibration;
    iterationWrite(async () => {
      const updated = await api("/iterations/" + escId(row.iteration_id) + "/compare", payload, crypto.randomUUID());
      iterationRenderDetail(updated); await iterationRefresh();
    });
  });
  $("iteration-review-form")?.addEventListener("submit", event => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(event.currentTarget));
    data.decision = event.submitter.value;
    iterationWrite(async () => {
      const updated = await api("/iterations/" + escId(row.iteration_id) + "/review", data, crypto.randomUUID());
      iterationRenderDetail(updated); await iterationRefresh();
    });
  });
}

async function iterationWrite(operation) {
  if (iterationState.busy) return;
  iterationState.busy = true;
  $("iteration-message").hidden = true;
  try { await operation(); }
  catch (error) { iterationError(error); }
  finally { iterationState.busy = false; }
}

function iterationActivate(active) {
  if (active === iterationState.active) return;
  iterationState.active = active;
  if (active) {
    iterationShell();
    iterationRefresh(true).then(() => {
      const params = new URLSearchParams(location.hash.split("?")[1] || "");
      if (!iterationState.active || (!params.has("attribution_id") && !params.has("online_attribution_id"))) return;
      const form = $("iteration-create-form");
      for (const field of ["kind", "case_id", "check_id", "attribution_id", "online_attribution_id"]) {
        form.elements[field].value = params.get(field) || "";
      }
      form.elements.baseline_run_id.value = params.get("run_id") || "";
      $("iteration-create").open = true;
    });
  } else ++iterationState.epoch;
}
