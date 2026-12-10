"use strict";

// Independent report/attribution workspace. The common router calls attributionActivate.
const attributionState = {active: false, request: 0, online: false, runs: [], runId: "", report: null, selected: null, busy: false};
const attrRoot = () => document.getElementById("attribution-center-root");
const attrEsc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const attrPercent = value => Number.isFinite(value) ? (value * 100).toFixed(1) + "%" : "未判定";
const attrLabel = state => ({draft:"待确认",confirmed:"已确认",insufficient:"证据不足"}[state] || "未归因");
const attrHref = source => source.evaluation_id
  ? "/api/v1/online-evaluations/" + encodeURIComponent(source.evaluation_id)
  : "/api/v1/runs/" + encodeURIComponent(source.run_id) + "/cases/" + encodeURIComponent(source.case_id) + "/explanation?" + new URLSearchParams({repeat_index: String(source.repeat_index)});
const attrPath = state => "/attributions/" + (state.online ? "online-evaluations/" : "runs/") + encodeURIComponent(state.runId);

function attrRender() {
  const root = attrRoot(), state = attributionState;
  if (!root || !state.active) return;
  const report = state.report, selected = state.selected;
  const opt = (value, label) => '<option value="' + attrEsc(value) + '">' + attrEsc(label) + '</option>';
  const disabled = state.busy ? "disabled" : "";
  const metric = report?.metrics;
  const row = (cells) => "<tr>" + cells.map(cell => "<td>"+cell+"</td>").join("") + "</tr>";
  const e = attrEsc;
  let html = `<section class="panel">
    <div class="panel-heading"><h2>评测报告与归因</h2>
    <button type="button" data-attr-action="refresh" class="text-button" ${disabled}>刷新</button></div>
    <label for="attr-source-select">来源</label>
    <select id="attr-source-select" ${disabled}><option value="offline">离线报告</option><option value="online" ${state.online ? "selected" : ""}>在线抽样</option></select>
    <label for="attr-run-select">${state.online ? "已完成在线评测" : "已完成 Run"}</label>
    <select id="attr-run-select" ${disabled}><option value="">请选择</option>${state.runs.map(option => opt(option.id, option.label)).join("")}</select>
    <p id="attr-error" role="alert" hidden></p></section>`;
  if (metric) {
    const card = (title, value, note) => `<div class="panel online-card"><span>${e(title)}</span><strong>${e(value)}</strong><small>${e(note)}</small></div>`;
    html += `<section class="panel"><div class="panel-heading"><h2>任务结果</h2></div>
      <div class="online-cards">${card("结果维度通过率", attrPercent(metric.task_completion.pass_rate), "按已判定结果统计")}
      ${card("可判定覆盖率", attrPercent(metric.task_completion.decidable_coverage), "证据不足不算失败")}
      ${card("纳入执行次数", metric.observed_attempts, "排除 " + metric.excluded_attempts + " 次")}</div>
      <p class="panel-note">${e(metric.note)}</p>
      <div class="table-scroll"><table class="result-table"><thead><tr>
        <th>k</th><th>完整组 / 总组</th><th>Pass@k</th><th>覆盖率</th><th>Pass^k</th><th>覆盖率</th>
      </tr></thead><tbody>${metric.repeated_success.map(item => row([
        item.k, item.complete_groups + "/" + item.cases, attrPercent(item.pass_at_k.pass_rate),
        attrPercent(item.pass_at_k.decidable_coverage), attrPercent(item.pass_power_k.pass_rate),
        attrPercent(item.pass_power_k.decidable_coverage)
      ])).join("")}</tbody></table></div>
      <p class="panel-note">Pass@k：前 k 次至少一次成功；Pass^k：前 k 次全部成功。本批观察值，不外推为生产可靠性。</p>
      </section>`;
  }
  if (report) {
    html += `<section class="panel"><div class="panel-heading"><h2>失败检查项</h2></div>
      ${report.failures.length ? `<div class="table-scroll"><table class="result-table"><thead><tr><th>Case / 轮次</th><th>检查项</th><th>现象</th><th>归因状态</th></tr></thead>
      <tbody>${report.failures.map((item,index) => row([
        '<a href="'+e(attrHref(item))+'">'+e(item.title)+'</a>' + (item.evaluation_id ? "" : " · " + (item.repeat_index+1)),
        e(item.check_id), e(item.reason || "无记录"),
        '<button type="button" class="text-button" data-attr-action="open" data-index="'+index+'" '+disabled+'>'+e(attrLabel(item.attribution_status))+'</button>'
      ])).join("")}</tbody></table></div>` : '<p class="panel-note">此运行没有失败检查项。</p>'}</section>`;
  }
  if (selected) {
    const review = selected.review || {};
    const categories = report.categories;
    const hasObserved = selected.reviewable_refs.length > 0;
    const reviewedDisabled = disabled || (selected.candidate_id ? "disabled" : "");
    const source = selected.source;
    const reference = source.evaluation_id ? "在线抽样" : "第 " + (source.repeat_index + 1) + " 次";
    const iteration = new URLSearchParams({...source.run_id
      ? {run_id: source.run_id, case_id: source.case_id, attribution_id: selected.id}
      : {online_attribution_id: selected.id},
      check_id: source.check_id, kind: review.category === "evaluator" ? "evaluator" : "agent"});
    html += `<section class="panel"><div class="panel-heading"><div><h2>失败归因：${e(source.check_id)}</h2><p>${e(selected.case_title)} · ${e(reference)} · ${e(attrLabel(selected.status))}</p></div></div>
      <p><strong>评测现象：</strong>${e(selected.check_reason || "未记录")}</p>
      ${selected.suggestion ? '<p><strong>待核实方向（非自动结论）：</strong>'+e(selected.suggestion)+'</p>' : '<p>缺少可核验的原始证据，暂不提供根因建议。</p>'}
      <p>${source.run_id ? `<a target="_blank" rel="noopener" href="/api/v1/runs/${e(encodeURIComponent(source.run_id))}/report?format=html">查看完整报告</a> · ` : ""}
        <a target="_blank" rel="noopener" href="${e(attrHref(source))}">原始检查证据（JSON）</a>
        ${(selected.trace_refs || []).map(ref => ` · <a href="${e(traceHref(ref))}">${ref.span_id ? "定位 Span" : "查看 Trace"} ${e(ref.trace_id.slice(0,8))}</a>`).join("")}</p>
      <div class="table-scroll"><table class="result-table"><thead><tr><th>引用</th><th>观测状态</th><th>Trace 定位</th></tr></thead><tbody>
      ${selected.evidence.map(item => row([e(item.ref), e(item.state === "missing" && selected.reviewable_refs.includes(item.ref) ? "已观测字段不存在" : item.state), item.span_ref ? '<a href="'+e(traceHref(item.span_ref))+'">定位 Span</a>' : "—"])).join("")}
      </tbody></table></div>
      <label for="attr-category">人工根因分类</label><select id="attr-category" ${reviewedDisabled}><option value="">请选择</option>${Object.entries(categories).map(([key,value]) => opt(key,value)).join("")}</select>
      <p>确认根因必须引用至少一项已观测证据：</p>
      <div>${selected.reviewable_refs.map(ref => '<label style="display:block"><input type="checkbox" name="attr-ref" value="'+e(ref)+'" '+(review.evidence_refs?.includes(ref)?"checked":"")+' '+reviewedDisabled+'> '+e(ref)+'</label>').join("") || "<p>无可选证据。</p>"}</div>
      <label for="attr-reason">审核说明（根据原始证据解释根因）</label>
      <textarea id="attr-reason" rows="4" maxlength="512" ${reviewedDisabled}>${e(review.reason || "")}</textarea>
      <div class="panel-heading"><button type="button" class="primary-button" data-attr-action="confirm" ${reviewedDisabled || (!hasObserved?"disabled":"")}>确认根因</button>
      <button type="button" class="text-button" data-attr-action="insufficient" ${reviewedDisabled}>标记证据不足</button>
      <button type="button" class="text-button" data-attr-action="candidate" ${disabled || (selected.candidate_id || selected.status!=="confirmed" || !["submitted","external_http","online"].includes(selected.data_kind) ? "disabled":"")}>回流 Case 候选</button></div>
      ${selected.candidate_id ? '<p>已回流候选：<code>'+e(selected.candidate_id)+'</code>，请到 <a href="#catalog">Case 中心</a> 审核。</p>' : ""}
      ${selected.status === "confirmed" && (source.run_id || selected.candidate_id)
        ? `<p><a href="#iteration?${e(iteration)}">创建${review.category === "evaluator" ? "评测标准" : "Agent"}迭代方案</a></p>`
        : ""}
      </section>`;
  }
  root.innerHTML = html;
  document.getElementById("attr-run-select").value = state.runId;
  if (selected) document.getElementById("attr-category").value = selected.review?.category || "";
}

async function attrRefresh() {
  const state = attributionState;
  const ticket = ++state.request;
  state.busy = true;
  attrRender();
  let error;
  try {
    const runs = (await api((state.online ? "/online-evaluations" : "/runs") + "?status=completed&offset=0&limit=100")).items;
    if (ticket !== state.request || !state.active) return;
    state.runs = runs.map(run => {
      const id = run.evaluation_id || run.run_id;
      return {id, label: (run.evaluation_id ? (run.task_type || run.agent_id) : (run.suite_title || run.suite_id)) + " · " + id.slice(0,8)};
    });
    if (state.runId && !state.runs.some(item => item.id === state.runId)) state.runId = "";
    state.runId ||= state.runs[0]?.id || "";
    const report = state.runId ? await api(attrPath(state)) : null;
    if (ticket !== state.request || !state.active) return;
    state.report = report;
    state.selected = null;
  } catch (err) { error = err; }
  finally {
    if (ticket === state.request) {
      state.busy = false;
      attrRender();
      if (error) attrError(error);
    }
  }
}

function attrError(error) {
  const message = document.getElementById("attr-error");
  if (message) { message.hidden = false; message.textContent = error.message || String(error); }
}

async function attrAction(action, index) {
  const state = attributionState;
  if (state.busy) return;
  if (action === "refresh") return attrRefresh();
  let payload;
  const current = state.selected;
  if (["confirm","insufficient"].includes(action)) {
    payload = {
      revision: current.revision, status: action === "confirm" ? "confirmed" : "insufficient",
      reason: document.getElementById("attr-reason").value,
      category: document.getElementById("attr-category").value || null,
      evidence_refs: [...attrRoot().querySelectorAll('[name="attr-ref"]:checked')].map(input => input.value),
    };
    if (!payload.reason.trim()) return attrError(new Error("请填写审核说明。"));
    if (action === "confirm" && (!payload.category || !payload.evidence_refs.length)) return attrError(new Error("请选择分类及证据。"));
  }
  state.busy = true;
  let error;
  try {
    if (action === "open") {
      const item = state.report.failures[index];
      const source = item.evaluation_id ? {evaluation_id: item.evaluation_id}
        : {run_id: item.run_id, case_id: item.case_id, repeat_index: item.repeat_index};
      state.selected = item.attribution_id ? await api("/attributions/"+item.attribution_id)
        : await api("/attributions", {...source, check_id: item.check_id});
    } else if (action === "candidate") {
      await api("/attributions/"+current.id+"/case-candidate", {});
      state.selected = await api("/attributions/"+current.id);
    } else if (payload) {
      state.selected = await api("/attributions/"+current.id+"/review", payload);
    }
    state.report = await api(attrPath(state));
  } catch (err) { error = err; }
  finally {
    state.busy = false;
    attrRender();
    if (error) attrError(error);
  }
}

function attributionActivate(active) {
  const state = attributionState, root = attrRoot();
  if (!root) return;
  if (!root.dataset.bound) {
    root.dataset.bound = "true";
    root.addEventListener("click", event => {
      const button = event.target.closest("[data-attr-action]");
      if (button) void attrAction(button.dataset.attrAction, Number(button.dataset.index));
    });
    root.addEventListener("change", event => {
      if (event.target.id === "attr-source-select") {
        state.online = event.target.value === "online";
        state.runId = "";
        state.runs = [];
        state.report = null;
        state.selected = null;
        void attrRefresh();
      }
      if (event.target.id === "attr-run-select") {
        state.runId = event.target.value;
        state.report = null;
        state.selected = null;
        if (state.runId) void attrRefresh();
        else attrRender();
      }
    });
  }
  if (state.active === active) return;
  state.active = active;
  if (active) void attrRefresh();
  else { state.request++; state.busy = false; }
}
