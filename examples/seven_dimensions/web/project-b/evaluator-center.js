"use strict";

const evaluatorActivate = (() => {
  const rootId = "evaluator-center-root";
  const path = "/evaluator-center";
  const statuses = {pass:"通过", fail:"失败", unknown:"证据不足", na:"不适用"};
  const reviewStatuses = {pending:"待复核", reviewed:"已复核", unavailable:"无可复核结果"};
  const categories = {must_pass:"必过", diagnostic:"诊断", high_risk:"高风险"};
  const h = (value) => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const json = value => h(JSON.stringify(value, null, 2));
  const pct = value => typeof value === "number" ? Math.round(value * 100) + "%" : "—";
  const formValues = form => Object.fromEntries(new FormData(form));
  let initialized = false, active = false, refreshing = null, root, versions = [], reviewTargets = [];
  let editing = null, targetRequest = 0;
  const example = [{category:"must_pass", check:{check_id:"answer-correct", dimension:"result", type:"contains", source:"output.text", expected:"确认"}}, {category:"diagnostic", check:{check_id:"latency", dimension:"efficiency", type:"lte", source:"metrics.agent_elapsed_ms", expected:5000}}];
  const request = (route, payload, key, method) => api(path + route, payload, key, method);
  const notify = (message, error = false) => { const el = root.querySelector("#eval-notice"); el.textContent = message || ""; el.classList.toggle("error", error); el.hidden = !message; };
  const option = (value, label) => `<option value="${h(value)}">${h(label)}</option>`;
  const options = (items, label, value, placeholder) => option("", placeholder) + items.map(x => option(value(x), label(x))).join("");
  const humanStatus = value => statuses[value] || value;
  const formatVersion = v => `${v.title} · v${v.version} · ${v.status === "published" ? "已发布" : "草稿"}`;
  const formatRun = run => `${run.suite_title || run.suite_id || "评测"} · ${run.run_id.slice(0, 10)}`;
  const formatOnlineReview = row => `${row.evaluation_id.slice(0, 10)} · ${reviewStatuses[row.status]}`;
  const refill = (name, markup) => {
    const select = root.querySelector(name), old = select.value;
    select.innerHTML = markup;
    if (Array.from(select.options).some(o => o.value === old)) select.value = old;
  };
  function init() {
    root.innerHTML = `
      <div class="eval-head">
        <p>在独立评测标准下判定结果；通过人工评测和校准让标准更可靠。</p>
        <button type="button" class="button secondary" id="eval-refresh">刷新</button>
      </div>
      <p class="notice" id="eval-notice" hidden role="status"></p>
      <div class="eval-grid">
      <section class="eval-panel">
        <h2>1. 评测标准管理</h2>
        <form id="eval-version-form" class="eval-form">
          <label>评测器 ID <input name="evaluator_id" placeholder="shopping-evaluator" required maxlength="64"></label>
          <label>名称 <input name="title" placeholder="购物任务评测器" required maxlength="120"></label>
          <label>说明 <input name="description" maxlength="300"></label>
          <label>父版本（可选）<select name="parent_version_id" id="eval-parent"><option value="">无</option></select></label>
          <label>Rubric JSON（每项含 category、check；可添加 case_ids 限定用例）
            <textarea name="rubrics" rows="10" required>${json(example)}</textarea>
          </label>
          <p class="subtle">必过项及高风险项会参与门禁；诊断项仅用于说明。已发布版本不可修改，请创建新版本。使用真实业务的断言和预期替换模板。</p>
          <div>
            <button class="button primary" type="submit">保存草稿</button>
            <button class="button secondary" type="button" id="eval-cancel-edit" hidden>取消编辑</button>
          </div>
        </form>
        <div id="eval-version-list" class="eval-list"></div>
      </section>
      <section class="eval-panel">
        <h2>2. 重评分</h2>
        <form id="eval-rescore-form" class="eval-form">
          <label>选择已发布评测器<select name="version_id" id="eval-rescore-version" required></select></label>
          <label>选择已有运行<select name="source_run_id" id="eval-rescore-run" required></select></label>
          <p class="subtle">复用原始执行证据，不再次调用被测 Agent。默认仅确定性评分，不调用 LLM Judge。</p>
          <button class="button primary" type="submit">开始重评分</button>
        </form>
        <div id="eval-rescore-list" class="eval-list"></div>
        <div id="eval-rescore-detail"></div>
      </section>
      <section class="eval-panel">
        <h2>3. 人工评测</h2>
        <form id="eval-review-form" class="eval-form">
          <label>选择已完成的运行<select name="run_id" id="eval-review-run"></select></label>
          <label>在线复核队列<select name="online_review_id" id="eval-review-online"></select></label>
          <label>选择检查项<select name="target" id="eval-review-target" required><option value="">先选择运行或在线复核</option></select></label>
          <div id="eval-review-evidence" class="subtle"></div>
          <label>评测员<input name="reviewer" required maxlength="120"></label>
          <label>人工判定<select name="status">${Object.entries(statuses).map(([key,value]) => option(key,value)).join("")}</select></label>
          <label>判定理由<textarea name="reason" rows="3" required maxlength="4000"></textarea></label>
          <button class="button primary" type="submit">提交独立判定</button>
        </form>
        <div id="eval-review-list" class="eval-list"></div>
      </section>
      <section class="eval-panel">
        <h2>4. 评测器校准</h2>
        <form id="eval-sample-form" class="eval-form">
          <label>人工评测记录<select name="review_id" id="eval-sample-review" required></select></label>
          <label>样本类型<select name="kind">${option("good","Good Case")}${option("bad","Bad Case")}${option("boundary","边界样本")}</select></label>
          <label>确认人<input name="confirmed_by" required maxlength="120"></label>
          <button class="button secondary" type="submit">确认加入校准集</button>
        </form>
        <div id="eval-sample-list" class="eval-list"></div>
        <form id="eval-calibration-form" class="eval-form">
          <label>待校准评测器版本<select name="version_id" id="eval-calibration-version" required></select></label>
          <button class="button primary" type="submit">校准并计算一致性</button>
        </form>
        <div id="eval-calibration-result" aria-live="polite"></div>
      </section>
      </div>`;
    root.querySelector("#eval-refresh").addEventListener("click", refresh);
    root.querySelector("#eval-review-run").addEventListener("change", () => {
      root.querySelector("#eval-review-online").value = "";
      loadTargets();
    });
    root.querySelector("#eval-review-online").addEventListener("change", () => {
      root.querySelector("#eval-review-run").value = "";
      loadTargets();
    });
    root.querySelector("#eval-review-target").addEventListener("change", showTarget);
    root.querySelector("#eval-cancel-edit").addEventListener("click", () => setVersionForm());
    root.querySelector("#eval-version-form").addEventListener("submit", submit(async data => {
      data.rubrics = JSON.parse(data.rubrics);
      if (editing) {
        await request("/versions/" + editing, data, undefined, "PATCH");
      } else {
        if (!data.parent_version_id) delete data.parent_version_id;
        await request("/versions", data);
      }
      setVersionForm();
      await refresh(); notify("评测器草稿已保存。");
    }));
    root.querySelector("#eval-rescore-form").addEventListener("submit", submit(async data => {
      const result = await request("/rescores", data, crypto.randomUUID());
      await refresh(); notify("已提交重评分：" + result.run_id + "。完成后刷新查看门禁。");
    }));
    root.querySelector("#eval-review-form").addEventListener("submit", submit(async data => {
      if (!data.target || !reviewTargets[Number(data.target)]) throw new Error("请选择检查项。");
      const selected = reviewTargets[Number(data.target)];
      const source = data.online_review_id ? {online_review_id:data.online_review_id} :
        {run_id:data.run_id,case_id:selected.case_id,repeat_index:selected.repeat_index};
      await request("/reviews", {...source,check_id:selected.check_id,reviewer:data.reviewer,status:data.status,reason:data.reason});
      await refresh(); notify("人工判定已保存，自动评分保持原样。");
    }));
    root.querySelector("#eval-sample-form").addEventListener("submit", submit(async data => {
      await request("/calibration/samples", data); await refresh(); notify("已加入校准集。");
    }));
    root.querySelector("#eval-calibration-form").addEventListener("submit", submit(async data => {
      const result = await request("/calibration/compare", data);
      const m = result.human_machine, hh = result.human_human;
      root.querySelector("#eval-calibration-result").innerHTML =
        `<h3>校准结果</h3><p>样本 ${m.total} | 人机一致率 ${pct(m.agreement)} | 可判定一致率 ${pct(m.binary_agreement)} | 人人一致率 ${pct(hh.agreement)}（${hh.total} 对）</p>
        <p>假阳性 ${m.false_positive} · 假阴性 ${m.false_negative} · 未知 ${m.unknown_count}</p><p class="subtle">${h(result.notes)}</p>
        <details><summary>完整混淆矩阵与逐项结果</summary><pre class="eval-json">${json(result)}</pre></details>`;
      notify("校准结果已保存：" + result.calibration_id);
    }));
    root.addEventListener("click", async ev => {
      const btn = ev.target.closest("button[data-eval-publish],button[data-eval-version],button[data-eval-edit],button[data-eval-summary]");
      if (!btn) return;
      btn.disabled = true;
      try {
        if (btn.dataset.evalPublish) {
          await request("/versions/" + btn.dataset.evalPublish + "/publish", {});
          if (editing === btn.dataset.evalPublish) setVersionForm();
          await refresh();
          notify("评测器版本已发布。");
        }
        if (btn.dataset.evalVersion || btn.dataset.evalEdit) {
          const version = versions.find(v => v.version_id === (btn.dataset.evalEdit || btn.dataset.evalVersion));
          setVersionForm(version, Boolean(btn.dataset.evalEdit));
          notify(editing ? "正在编辑草稿。" : "已载入基线版本，可修改并保存为新草稿。");
        }
        if (btn.dataset.evalSummary) {
          const result = await request("/rescores/" + btn.dataset.evalSummary);
          root.querySelector("#eval-rescore-detail").innerHTML = `<h3>门禁：${h(humanStatus(result.gate_status))}</h3><pre class="eval-json">${json(result.rows)}</pre>`;
        }
      } catch (err) { notify(err.message, true); }
      finally { btn.disabled = false; }
    });
  }
  function setVersionForm(version, edit = false) {
    const form = root.querySelector("#eval-version-form");
    form.reset();
    editing = edit ? version.version_id : null;
    form.elements.evaluator_id.disabled = form.elements.parent_version_id.disabled = edit;
    root.querySelector("#eval-cancel-edit").hidden = !version;
    if (!version) return;
    form.elements.evaluator_id.value = version.evaluator_id;
    form.elements.title.value = version.title;
    form.elements.description.value = version.description;
    form.elements.parent_version_id.value = edit ? version.parent_version_id || "" : version.version_id;
    form.elements.rubrics.value = JSON.stringify(version.rubrics, null, 2);
    form.elements.title.focus();
  }
  function submit(action) {
    return async evt => {
      evt.preventDefault();
      const btn = evt.submitter || evt.currentTarget.querySelector("button[type=submit]");
      btn.disabled = true;
      try { await action(formValues(evt.currentTarget)); }
      catch (err) { notify(err.message, true); }
      finally { btn.disabled = false; }
    };
  }
  async function loadTargets() {
    const run = root.querySelector("#eval-review-run").value;
    const onlineReview = root.querySelector("#eval-review-online").value;
    const requestId = ++targetRequest;
    reviewTargets = [];
    refill("#eval-review-target", option("", run || onlineReview ? "加载检查项…" : "先选择运行或在线复核"));
    showTarget();
    if (!run && !onlineReview) return;
    try {
      const rows = onlineReview ? await loadOnlineTargets(onlineReview) : (await api("/runs/" + run + "/report")).cases;
      if (requestId !== targetRequest) return;
      reviewTargets = (rows || []).flatMap(row => (row.checks || []).map(check => ({
        ...check, case_id:row.case_id, repeat_index:row.repeat_index ?? 0, case_input:row.input,
        case_output:row.output, case_trace:row.trace, trace_snapshot_id:row.trace_snapshot_id
      })));
      const choices = reviewTargets.map((row, i) => option(String(i),
        [row.case_id, onlineReview ? null : "#" + row.repeat_index, row.check_id, humanStatus(row.status)].filter(Boolean).join(" · ")));
      refill("#eval-review-target", option("", choices.length ? "选择检查项" : "无可复核的检查项") + choices.join(""));
    } catch (err) { if (requestId === targetRequest) notify(err.message, true); }
  }
  async function loadOnlineTargets(id) {
    const row = await request("/online-reviews/" + id);
    const checks = (row.rubric_results || []).filter(check => row.review_check_ids.includes(check.check_id))
      .map(check => ({...check, trace_refs:check.trace_refs?.length ? check.trace_refs : row.trace_refs}));
    return [{...row.evidence.record,case_id:row.case_id,checks,trace_snapshot_id:row.evidence_snapshot_id}];
  }
  function showTarget() {
    const value = root.querySelector("#eval-review-target").value;
    const row = value === "" ? null : reviewTargets[Number(value)];
    const refs = row?.trace_refs?.map(ref => refLink(ref)).join(" ") || "";
    root.querySelector("#eval-review-evidence").innerHTML = row ? `<strong>自动评分：</strong>${h(humanStatus(row.status))} · ${h(row.reason)} <span>${refs}</span><details><summary>评分标准、输入输出及证据</summary><pre class="eval-json">${json({criterion:row.criterion,source:row.source,expected:row.expected,input:row.case_input,output:row.case_output,evidence_refs:row.evidence_refs,trace_evidence_refs:row.trace_evidence_refs,trace:row.case_trace,trace_snapshot_id:row.trace_snapshot_id})}</pre></details>` : "";
  }
  function refresh() {
    refreshing ||= refreshLists().finally(() => { refreshing = null; });
    return refreshing;
  }
  async function refreshLists() {
    try {
      const [versionRows, runs, reviews, samples, rescores, onlineReviews] = (await Promise.all([
        request("/versions"), api("/runs?status=completed&limit=100"), request("/reviews"),
        request("/calibration/samples"), request("/rescores"), request("/online-reviews?limit=100")
      ])).map(response => response.items);
      versions = versionRows;
      refill("#eval-parent", options(versions,formatVersion,v=>v.version_id,"无父版本"));
      refill("#eval-rescore-version", options(versions.filter(v=>v.status==="published"),formatVersion,v=>v.version_id,"选择已发布版本"));
      refill("#eval-calibration-version", options(versions,formatVersion,v=>v.version_id,"选择版本"));
      refill("#eval-rescore-run", options(runs,formatRun,v=>v.run_id,"选择已完成运行"));
      refill("#eval-review-run", options(runs,formatRun,v=>v.run_id,"选择已完成运行"));
      refill("#eval-review-online", options(onlineReviews,formatOnlineReview,r=>r.review_id,"选择在线复核"));
      refill("#eval-sample-review", options(reviews,r=>r.target.case_id+" · "+r.target.check_id+" · "+r.reviewer+" · "+humanStatus(r.human.status),r=>r.review_id,"选择人工评测"));
      root.querySelector("#eval-version-list").innerHTML = versions.map(v=>`<article><strong>${h(formatVersion(v))}</strong><small>${h(v.evaluator_id)} · ${v.rubrics.length} 项检查</small><div>${v.status==="draft"?`<button type="button" class="button secondary" data-eval-edit="${h(v.version_id)}">编辑草稿</button> <button type="button" class="button secondary" data-eval-publish="${h(v.version_id)}">发布</button>`:""} <button type="button" class="button secondary" data-eval-version="${h(v.version_id)}">派生新版本</button></div><details><summary>查看 Rubric</summary><pre class="eval-json">${json(v.rubrics)}</pre></details></article>`).join("") || '<p class="subtle">尚未创建评测器。</p>';
      root.querySelector("#eval-rescore-list").innerHTML = rescores.map(r=>`<article><strong>${h(r.run_id.slice(0,12))} · ${h(r.status)}</strong><small>${h(r.source_run_id)} → ${h(r.version_id)}</small>${r.status==="completed"?`<button type="button" class="button secondary" data-eval-summary="${h(r.run_id)}">查看分类门禁</button>`:""}</article>`).join("") || '<p class="subtle">尚未提交重评分。</p>';
      root.querySelector("#eval-review-list").innerHTML = reviews.map(r=>`<article><strong>${r.target.online_review_id ? "在线 · " : ""}${h(r.target.case_id)} · ${h(r.target.check_id)}</strong><small>自动：${h(humanStatus(r.target.automatic.status))} / ${h(r.reviewer)}：${h(humanStatus(r.human.status))}</small><p>${h(r.human.reason)}</p></article>`).join("") || '<p class="subtle">暂无人工评测。</p>';
      root.querySelector("#eval-sample-list").innerHTML = samples.map(r=>`<article><strong>${h(r.kind)} · ${h(r.target.check_id)}</strong><small>参考判定：${h(humanStatus(r.expected_status))} · 确认：${h(r.confirmed_by)}</small></article>`).join("") || '<p class="subtle">暂无校准样本。</p>';
    } catch(err) { notify(err.message, true); }
  }
  function activate(next) {
    if (!next) { active = false; return; }
    root = document.getElementById(rootId);
    if (!root) return;
    if (!initialized) { init(); initialized = true; }
    if (!active) refresh();
    active = true;
  }
  activate.openOnlineReview = async id => {
    await refresh();
    const select = root.querySelector("#eval-review-online");
    if (!Array.from(select.options).some(o => o.value === id)) {
      const row = await request("/online-reviews/" + id);
      select.add(new Option(formatOnlineReview({...row,status:row.review_status}), id));
    }
    root.querySelector("#eval-review-run").value = "";
    select.value = id;
    await loadTargets();
    select.focus();
  };
  return activate;
})();
