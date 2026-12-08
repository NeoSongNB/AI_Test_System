"use strict";

const caseCenterUI = (() => {
  const root = "/case-center";
  const scopes = { end_to_end: "端到端", process: "过程评测" };
  const kinds = { good: "黄金集", bad: "错题集", challenge: "挑战集" };
  const lifecycle = { draft: "草稿", published: "已发布", legacy: "历史版本" };
  const sources = { offline: "离线运行", manual: "人工导入", feedback: "用户反馈", online: "在线抽样" };
  const reviewStates = { pending: "待审核", approved: "已通过", rejected: "已驳回" };
  const templates = {
    single: "单轮任务", multi: "多轮任务", workflow: "核心业务流程", branch: "条件分支",
    edge: "边界与异常场景", skill: "Skill 调用", tool: "Tool 调用",
  };
  const fieldNames = {
    title: "名称", description: "描述", domain: "业务领域", scenario: "业务场景", evaluation_scope: "评测范围",
    case_type: "样本类型", case_version: "Case 版本", input: "任务输入", context: "业务上下文", turns: "多轮输入",
    environment: "环境条件", expected: "预期值", expected_behavior: "预期行为", expected_outcome: "预期结果",
    rubric_refs: "评测标准引用", checks: "检查项", tags: "标签", guard_for: "规则保护项",
    enabled: "启用状态", provenance: "来源", explainability: "检查说明",
  };
  let tab = "suites";
  let candidateFilter = "pending";
  let candidates = [];
  let onSubmit;
  let onCommand;
  let draftBatch;
  let generation;

  const chr = (value) => JSON.stringify(value, null, 2);
  const btn = (name, command, id = "", style = "text-button") =>
    `<button class="${style}" type="button" data-center="${e(command)}" data-id="${e(id)}">${e(name)}</button>`;
  const opts = (values, chosen) => Object.entries(values).map(([key, label]) =>
    `<option value="${e(key)}" ${key === chosen ? "selected" : ""}>${e(label)}</option>`).join("");
  const select = (id, text, values, chosen, attributes = "") =>
    `<label class="stack">${e(text)}<select id="${id}" ${attributes}>${opts(values, chosen)}</select></label>`;
  const input = (id, text, value = "", attrs = "") =>
    `<label class="stack">${e(text)}<input id="${id}" value="${e(value)}" ${attrs}></label>`;
  const area = (id, text, value = "", rows = 3, attrs = "") =>
    `<label class="stack">${e(text)}<textarea id="${id}" rows="${rows}" ${attrs}>${e(value)}</textarea></label>`;
  const pre = (value) => `<pre class="json-display">${e(chr(value))}</pre>`;
  const disclosure = (name, body, open = false) =>
    `<details class="center-details" ${open ? "open" : ""}><summary>${e(name)}</summary><div class="stack">${body}</div></details>`;
  const jsonDetails = (name, value, open = false) => disclosure(name, pre(value), open);
  const meta = (value) => `<code class="row-meta">${e(value)}</code>`;
  const stateBadge = (key, names) => badge(({ draft:"pending", published:"pass", legacy:"na", approved:"pass", rejected:"fail" })[key] || key, names[key]);
  const capture = (id) => $(id).value.trim();
  const tags = (id) => capture(id).split(/[,，]/).map(tag => tag.trim()).filter(Boolean);
  const suitePath = (key) => {
    const [id, version] = key.split("@");
    return `${root}/suites/${escId(id)}/versions/${escId(version)}`;
  };
  const byKey = (key) => state.suites.find(suite => suiteKey(suite) === key);

  function parse(value, label) {
    try { return JSON.parse(value.replace(/^\uFEFF/, "")); }
    catch { throw new RequestError(`${label} 须为有效 JSON。`); }
  }

  function table(headers, rows, empty) {
    if (!rows.length) return `<p class="center-empty">${e(empty)}</p>`;
    return `<table class="center-table"><thead><tr>${headers.map(name => `<th scope="col">${e(name)}</th>`).join("")}</tr></thead><tbody>
      ${rows.map(cells => `<tr>${cells.map((cell, index) => index ?
        `<td><span class="center-cell-label" aria-hidden="true">${e(headers[index])}</span>${cell}</td>` :
        `<th scope="row">${cell}</th>`).join("")}</tr>`).join("")}
      </tbody></table>`;
  }

  function suiteFilters() {
    const current = $("center-scope-filter").value;
    const scenario = $("center-scenario-filter").value.trim().toLowerCase();
    const kind = $("center-kind-filter").value;
    const tag = $("center-tag-filter").value.trim().toLowerCase();
    return state.suites.filter(suite => (!current || suite.evaluation_scope === current) &&
      (!scenario || suite.scenario.toLowerCase().includes(scenario)) && (!kind || suite.case_type === kind) &&
      (!tag || suite.tags.some(value => value.toLowerCase().includes(tag))));
  }

  function renderSuites() {
    const suites = suiteFilters().sort((left, right) => left.suite_id.localeCompare(right.suite_id) ||
      Number(right.suite_version) - Number(left.suite_version));
    $("center-suite-table").innerHTML = table(
      ["评测集", "业务场景", "评测范围", "样本类型", "版本状态", "Case", "操作"],
      suites.map(suite => [
        `${btn(suite.title, "suite-detail", suiteKey(suite))}${meta(suite.suite_id)}`, e(suite.scenario || "—"),
        e(scopes[suite.evaluation_scope]), e(kinds[suite.case_type]),
        `<span class="center-version">v${e(suite.suite_version)} ${stateBadge(suite.lifecycle, lifecycle)}</span>`,
        e(suite.case_count), suite.lifecycle === "published" ? btn("发起评测", "run", suiteKey(suite))
          : suite.lifecycle === "draft" ? btn("编辑草稿", "suite-edit", suiteKey(suite)) : "—",
      ]), state.suites.length ? "没有符合筛选条件的评测集。" : "创建评测集草稿，或导入已有的评测集 JSON。");
  }

  function render() {
    for (const button of document.querySelectorAll("[data-center-tab]")) {
      const active = button.dataset.centerTab === tab;
      button.setAttribute("aria-pressed", active);
      $(button.getAttribute("aria-controls")).hidden = !active;
    }
    renderSuites();
    $("center-case-table").innerHTML = table(["Case", "分类", "最新版本", "操作"], state.catalogCases.map(({ definition, frozen }) => [
      `${btn(definition.title, "case-detail", definition.case_id)}${meta(definition.case_id)}`,
      `${e(scopes[definition.evaluation_scope || "end_to_end"])} / ${e(kinds[definition.case_type || "good"])}`,
      `v${e(definition.case_version)} ${frozen ? badge("na", "已快照") : ""}`,
      `<div class="toolbar">${btn(frozen ? "创建新版" : "编辑", "case-edit", definition.case_id)}
        ${btn("导出 JSON", "case-export", definition.case_id)}</div>`,
    ]), "手动创建、导入 JSON 或用 AI 生成待确认的 Case。");
    $("center-candidate-table").innerHTML = table(["候选 Case", "来源", "分类建议", "状态", "操作"], candidates.map(row => [
      e(row.title), `${e(sources[row.source.kind])}${row.source.run_id ? meta(row.source.run_id) : ""}`,
      e(kinds[row.case_type]), stateBadge(row.status, reviewStates),
      btn(row.status === "pending" ? "查看并审核" : "查看审核记录", "candidate", row.id),
    ]), "当前筛选下没有候选 Case。");
  }

  function dialog(title, body, { submit, label = "保存", command, actions = "" } = {}) {
    onSubmit = submit;
    onCommand = command;
    $("center-title").textContent = title;
    $("center-dialog-body").innerHTML = body;
    $("center-dialog-actions").innerHTML = `<button type="button" class="button secondary" data-close="center-dialog">关闭</button>
      ${actions}${submit ? `<button type="submit" class="button primary">${e(label)}</button>` : ""}`;
    $("center-error").hidden = true;
    if (!$("center-dialog").open) $("center-dialog").showModal();
    $("center-dialog").scrollTop = 0;
  }

  async function refreshAssets() {
    [state.suites, state.catalogCases] = await Promise.all([listAll("/suites"), listAll("/cases")]);
  }

  async function refreshCandidates() {
    let status;
    do {
      status = candidateFilter;
      candidates = await listAll(root + "/candidates", status ? { status } : {});
    } while (status !== candidateFilter);
  }

  function download(name, value) {
    const url = URL.createObjectURL(new Blob([chr(value) + "\n"], { type: "application/json" }));
    const link = Object.assign(document.createElement("a"), { href: url, download: name + ".json" });
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function suiteEditor(suite) {
    dialog(suite ? "编辑评测集草稿" : "创建评测集草稿", `<div class="center-form-grid">
      ${suite ? "" : input("cc-suite-id", "评测集 ID", "", 'required pattern="[a-z0-9][a-z0-9_\\-]{0,47}" maxlength="48"')}
      ${input("cc-suite-title", "评测集名称", suite?.title, 'required maxlength="512"')}
      ${input("cc-suite-scenario", "业务场景", suite?.scenario, 'maxlength="4000"')}
      ${select("cc-suite-scope", "评测范围", scopes, suite?.evaluation_scope)}
      ${select("cc-suite-kind", "样本类型", kinds, suite?.case_type)}
      ${input("cc-suite-tags", "标签（逗号分隔）", suite?.tags.join(", "))}
      </div>${area("cc-suite-description", "说明", suite?.description, 3, 'maxlength="4000"')}`, {
      label: suite ? "保存草稿" : "创建草稿",
      submit: async () => {
        const payload = { title: capture("cc-suite-title"), description: capture("cc-suite-description"),
          scenario: capture("cc-suite-scenario"), evaluation_scope: capture("cc-suite-scope"),
          case_type: capture("cc-suite-kind"), tags: tags("cc-suite-tags") };
        if (!suite) payload.suite_id = capture("cc-suite-id");
        const saved = await api(suite ? suitePath(suiteKey(suite)) : root + "/suites", payload, undefined, suite ? "PUT" : "POST");
        await refreshAssets();
        await showSuite(suiteKey(saved));
      },
    });
  }

  function versionsFor(id) {
    return state.catalogCases.find(row => row.definition.case_id === id)?.versions || [];
  }

  async function showSuite(key) {
    const path = suitePath(key);
    const [suite, members] = await Promise.all([api(path), api(path + "/members")]);
    const draft = suite.lifecycle === "draft";
    const publish = draft ? btn("发布并冻结", "suite-publish", key, "button primary") : "";
    const run = suite.lifecycle === "published" ? btn("发起评测", "run", key, "button primary") : "";
    const options = Object.fromEntries(state.catalogCases.map(({ definition }) => [definition.case_id, `${definition.title} / ${definition.case_id}`]));
    const firstCase = Object.keys(options)[0];
    const revisionChoices = Object.fromEntries(suite.versions.filter(row => row.suite_version !== suite.suite_version)
      .map(row => [row.suite_version, `v${row.suite_version} · ${lifecycle[row.lifecycle]}`]));
    const memberRows = members.items.map(row => [
      e(row.title) + meta(row.case_id), "v" + e(row.case_version), row.linked ? "Case 库" : "内嵌",
      draft ? btn("移除", "member-remove", `${row.case_id}@${row.case_version}`) : "—",
    ]);
    dialog(`${suite.title} · v${suite.suite_version}`, `<div class="center-summary">
      ${stateBadge(suite.lifecycle, lifecycle)}<span>${e(scopes[suite.evaluation_scope])}</span><span>${e(kinds[suite.case_type])}</span>
      ${suite.scenario ? `<span>${e(suite.scenario)}</span>` : ""}${suite.published_at ? `<span>发布于 ${e(timeLabel(suite.published_at))}</span>` : ""}
      </div>${suite.description ? `<p>${e(suite.description)}</p>` : ""}
      <div class="toolbar">${draft ? btn("编辑草稿", "suite-edit", key) : ""}
      ${btn("派生新草稿", "suite-derive", key)}${btn("导出 JSON", "suite-export", key)}</div>
      <h3>Case 成员</h3><div class="table-scroll">${table(["Case", "固定版本", "来源", "操作"], memberRows, "尚未添加 Case。")}</div>
      ${draft && firstCase ? `<div class="center-form-grid">
        ${select("cc-member-case", "添加 Case", options, firstCase)}
        ${select("cc-member-version", "Case 版本", versionOptions(firstCase), versionsFor(firstCase)[0])}
        ${btn("添加指定版本", "member-add", "", "button secondary")}</div>` : ""}
      ${draft && !firstCase ? '<p class="subtle">先在 Case 构建中创建用例，再添加指定版本。</p>' : ""}
      ${disclosure("版本历史", suite.versions.map(row => `<div class="center-history-row">
        <span>v${e(row.suite_version)} ${stateBadge(row.lifecycle, lifecycle)}</span><span>${row.case_count} 道 Case</span>
        <span>${row.run_count} 次运行</span>${row.suite_version !== suite.suite_version ? btn("打开", "suite-detail", suiteKey(row)) : "<span>当前版本</span>"}</div>`).join("") +
        (Object.keys(revisionChoices).length ? `<div class="center-form-grid">${select("cc-compare-base", "对比基准", revisionChoices, suite.base_version)}
          ${btn("查看差异", "suite-diff", key, "button secondary")}</div>` : ""), suite.versions.length > 1)}`, {
      actions: publish + run,
      command: async (command, dataId) => {
        if (command !== "member-add" && command !== "member-remove") return false;
        const [caseId, version] = command === "member-add" ? [capture("cc-member-case"), capture("cc-member-version")] : dataId.split("@");
        await api(path + "/members", { action: command === "member-add" ? "add" : "remove", case_id: caseId, case_version: version }, undefined, "PUT");
        await refreshAssets();
        await showSuite(key);
        return true;
      },
    });
  }

  function versionOptions(id) {
    return Object.fromEntries(versionsFor(id).map(version => [version, "v" + version]));
  }

  async function showDiff(key, base) {
    const diff = await api(suitePath(key) + "/diff?" + query({ base_version: base }));
    const names = (rows) => rows.map(row => `<li>${e(row.title)} ${meta(row.case_id + "@"+ row.case_version)}</li>`).join("");
    const metaRows = Object.entries(diff.metadata).map(([field, values]) =>
      `<h3>${e(fieldNames[field] || field)}</h3>${pre(values)}`).join("");
    const changes = diff.changed.map(row => jsonDetails(`${row.after.title} · ${row.fields.map(field => fieldNames[field] || field).join("、")}`,
      Object.fromEntries(row.fields.map(field => [field, { before: row.before[field], after: row.after[field] }])))).join("");
    dialog(`版本差异 · v${base} → v${diff.suite_version}`, `<div class="center-summary"><span>新增 ${diff.added.length}</span>
      <span>移除 ${diff.removed.length}</span><span>修改 ${diff.changed.length}</span></div>
      ${diff.added.length ? `<h3>新增 Case</h3><ul>${names(diff.added)}</ul>` : ""}
      ${diff.removed.length ? `<h3>移除 Case</h3><ul>${names(diff.removed)}</ul>` : ""}
      ${changes}${metaRows}${diff.order_changed ? "<p>现有 Case 的次序有变动。</p>" : ""}
      ${!changes && !diff.added.length && !diff.removed.length && !metaRows && !diff.order_changed ? "<p>评测集定义一致。</p>" : ""}`,
      { actions: btn("返回评测集", "suite-detail", key, "button secondary") });
  }

  const basicCheck = { check_id: "has-output", dimension: "result", type: "exists", source: "output", required: true };

  function fromTemplate(name) {
    const multi = name === "multi";
    const process = ["workflow", "branch", "skill", "tool"].includes(name);
    const challenge = ["edge", "branch"].includes(name);
    const operationCheck = { check_id: "operation-recorded", dimension: "process", type: "exists", source: "trace[0]", required: true };
    return {
      input: multi ? null : "", turns: multi ? [{ message: "第一轮任务输入" }, { message: "第二轮补充条件" }] : [],
      evaluation_scope: process ? "process" : "end_to_end", case_type: challenge ? "challenge" : "good",
      checks: process ? [operationCheck] : [basicCheck],
      ...(name === "branch" ? { context: { condition: "填写触发分支的条件" } } : {}),
      ...(name === "workflow" ? { expected_behavior: "填写关键步骤及先后顺序" } : {}),
      ...(name === "skill" || name === "tool" ? { expected_behavior: "填写应调用的名称、参数与顺序" } : {}),
      ...(name === "edge" ? { environment: { public: {} }, expected_outcome: "填写边界条件及正确的异常处理结果" } : {}),
    };
  }

  function caseFields(item = {}, identityLocked = false) {
    const task = item.input ?? "";
    const taskFormat = typeof task === "string" ? "text" : "json";
    const behavior = item.expected_behavior == null ? "" : chr(item.expected_behavior);
    const outcome = item.expected_outcome == null ? "" : chr(item.expected_outcome);
    return `<div class="center-form-grid">
      ${input("cc-case-id", "Case ID", item.case_id, `required pattern="[a-z0-9][a-z0-9_\\-]{0,63}" maxlength="64" ${identityLocked ? "readonly" : ""}`)}
      ${input("cc-case-title", "Case 名称", item.title, 'required maxlength="512"')}
      ${input("cc-case-version", "Case 版本", item.case_version || "1", 'required inputmode="numeric" pattern="[1-9][0-9]{0,8}"')}
      ${input("cc-case-scenario", "业务场景", item.scenario, 'maxlength="4000"')}
      ${select("cc-case-scope", "评测范围", scopes, item.evaluation_scope)}
      ${select("cc-case-kind", "样本类型", kinds, item.case_type)}
      ${input("cc-case-tags", "标签（逗号分隔）", (item.tags || []).join(", "))}
      </div>
      ${select("cc-case-format", "输入格式", { text:"文本", json:"JSON" }, taskFormat)}
      ${area("cc-case-input", "任务输入（填写多轮输入时可留空）", taskFormat === "text" ? task : chr(task))}
      ${disclosure("上下文与运行环境", '<p class="subtle">被测 Agent 可按映射读取业务上下文、当前轮输入及 environment.public。</p>' +
        area("cc-case-context", "业务上下文 JSON", chr(item.context || {}), 2) +
        area("cc-case-turns", "多轮输入 JSON 数组", chr(item.turns || []), 3) +
        area("cc-case-environment", "环境前置条件 JSON", chr(item.environment || {}), 3), !!item.turns?.length)}
      ${disclosure("预期结果与评分标准", '<p class="subtle">检查项决定评分结果。预期行为、预期结果和标准引用保存在评测侧。</p>' +
        area("cc-case-behavior", "预期行为（文本或 JSON）", behavior, 2) +
        area("cc-case-outcome", "预期结果（文本或 JSON）", outcome, 2) +
        area("cc-case-expected", "预期值 JSON 对象", chr(item.expected || {}), 2) +
        area("cc-case-checks", "可执行检查 JSON 数组", chr(item.checks || []), 5, 'spellcheck="false"') +
        area("cc-case-rubrics", "标准引用 JSON 数组（rule_version_id）", chr(item.rubric_refs || []), 2), true)}`;
  }

  function textOrJson(id) {
    const value = capture(id);
    if (!value) return null;
    if (/^[\[{"-]|^(true|false|null|\d)/.test(value)) {
      try { return JSON.parse(value); } catch { /* Free text can start with punctuation or a number. */ }
    }
    return value;
  }

  function readCase(base) {
    const value = $("cc-case-input").value;
    const input = !value.trim() ? null : capture("cc-case-format") === "text" ? value : parse(value, "任务输入");
    const checks = parse(capture("cc-case-checks"), "可执行检查");
    const turns = parse(capture("cc-case-turns"), "多轮输入");
    if (!value.trim() && !turns?.length && base?.input !== null) throw new RequestError("请填写任务输入或多轮输入。");
    return { ...base, case_id: capture("cc-case-id"), title: capture("cc-case-title"),
      case_version: capture("cc-case-version"), scenario: capture("cc-case-scenario"),
      evaluation_scope: capture("cc-case-scope"), case_type: capture("cc-case-kind"), tags: tags("cc-case-tags"),
      input, context: parse(capture("cc-case-context"), "业务上下文"), turns,
      environment: parse(capture("cc-case-environment"), "运行环境"), expected_behavior: textOrJson("cc-case-behavior"),
      expected_outcome: textOrJson("cc-case-outcome"), expected: parse(capture("cc-case-expected"), "预期值"),
      checks, rubric_refs: parse(capture("cc-case-rubrics"), "标准引用") };
  }

  function editCase(item = null, fork = false) {
    const base = item ? { ...item, case_version: fork ? String(Number(item.case_version) + 1) : item.case_version } : null;
    const body = caseFields(base || fromTemplate("single"), !!item);
    const choose = `<div class="center-form-grid">${select("cc-template", "场景模板", templates, "single")}
      ${btn("填入模板字段", "use-template", "", "button secondary")}</div>`;
    dialog(item ? fork ? "创建 Case 新版本" : "编辑 Case" : "手动创建 Case",
      (item ? "" : choose) + `<div class="stack" id="cc-case-fields">${body}</div>`, {
      label: item ? "保存版本" : "保存 Case",
      submit: async () => {
        const editing = item && !fork;
        const result = await api(editing ? "/cases/" + escId(item.case_id) : "/cases", readCase(base), undefined, editing ? "PUT" : "POST");
        await refreshAssets();
        await showCase(result.definition.case_id, result.definition.case_version);
      },
      command: async (command) => {
        if (command !== "use-template") return false;
        const retained = Object.fromEntries(["id", "title", "version", "scenario", "tags"].map(field => [field, capture("cc-case-" + field)]));
        $("cc-case-fields").innerHTML = caseFields({ ...fromTemplate(capture("cc-template")), case_id: retained.id,
          title: retained.title, case_version: retained.version, scenario: retained.scenario, tags: retained.tags.split(/[,，]/) });
        return true;
      },
    });
  }

  async function showCase(id, version) {
    const path = "/cases/" + escId(id);
    const detail = await api(path + (version ? "?" + query({ version }) : ""));
    const item = detail.definition;
    const revision = item.case_version;
    const siblings = Object.fromEntries(detail.versions.map(value => [value, "v" + value]));
    dialog(`${item.title} · v${revision}`, `<div class="center-summary">${meta(item.case_id)}
      <span>${e(scopes[item.evaluation_scope || "end_to_end"])}</span><span>${e(kinds[item.case_type || "good"])}</span>
      ${detail.frozen ? badge("na", "已快照") : ""}</div>
      <div class="center-form-grid">${select("cc-case-history", "版本", siblings, revision)}
      ${btn("读取版本", "case-read-version", id, "button secondary")}</div>
      ${jsonDetails("任务输入", { input: item.input, context: item.context, turns: item.turns, environment: item.environment }, true)}
      ${jsonDetails("评分标准", { expected_behavior: item.expected_behavior, expected_outcome: item.expected_outcome,
        expected: item.expected, checks: item.checks, rubric_refs: item.rubric_refs, explainability: item.explainability }, true)}
      ${item.provenance && Object.keys(item.provenance).length ? jsonDetails("来源", item.provenance) : ""}`, {
      actions: btn("导出 JSON", "case-export", `${id}@${revision}`, "button secondary") +
        (!detail.frozen ? btn("编辑", "case-edit-version", `${id}@${revision}`, "button secondary") : "") +
        `<button type="button" class="button secondary" data-action="${detail.frozen ? "detail-case" : "edit-case"}" data-id="${e(id)}" data-version="${e(revision)}">检查说明</button>`,
    });
  }

  async function importValue() {
    const file = $("cc-json-file").files[0];
    const pasted = $("cc-json-input").value;
    if (pasted.trim()) return parse(pasted, "导入内容");
    if (!file || file.size > 1024 * 1024) throw new RequestError("选择不超过 1 MiB 的 JSON 文件，或粘贴 JSON。");
    return parse(await file.text(), "导入文件");
  }

  function importDialog(isSuite) {
    dialog(isSuite ? "导入评测集 JSON" : "导入 Case JSON", `<p class="subtle">${isSuite ? "导入内容保存为草稿，可预览 Case 成员后再确认。" : "支持单个 Case 或 Case 数组，最多 50 道。"} </p>
      <label class="stack">选择 JSON 文件<input id="cc-json-file" type="file" accept=".json,application/json"></label>
      ${area("cc-json-input", "或粘贴 JSON", "", 8, 'spellcheck="false"')}`, {
      label: "校验并预览",
      submit: async () => {
        const payload = await importValue();
        const validate = root + (isSuite ? "/suites/validate" : "/cases/validate");
        const result = await api(validate, payload);
        const items = isSuite ? result.cases : result.items;
        dialog(isSuite ? "确认导入评测集草稿" : "确认导入 Case", `${isSuite ? `<h3>${e(result.title)} · v${e(result.suite_version)}</h3>` : ""}
          <p>${items.length} 道 Case 通过校验。</p>${items.map(item => jsonDetails(item.title, item)).join("")}`, {
          label: isSuite ? "导入为草稿" : "确认入库",
          submit: async () => {
            const saved = await api(root + (isSuite ? "/suites" : "/cases/import"), isSuite ? payload : result.items);
            await refreshAssets();
            if (isSuite) await showSuite(suiteKey(saved));
            else { $("center-dialog").close(); setNotice("Case 已入库。"); }
          },
        });
      },
    });
  }

  function generatorForm() {
    dialog("AI 辅助生成 Case", `${area("cc-ai-task", "业务 SOP 或任务描述", "", 6, 'required maxlength="12000"')}
      <div class="center-form-grid">${select("cc-ai-template", "场景模板", templates, "single")}
      ${input("cc-ai-scenario", "业务场景", "", 'maxlength="512"')}
      ${select("cc-ai-scope", "评测范围", scopes, "end_to_end")}
      ${select("cc-ai-kind", "样本类型", kinds, "good")}
      ${input("cc-ai-count", "生成条数", "3", 'type="number" min="1" max="8" required')}</div>
      <p class="subtle">生成会将上述描述发送给本机配置的 Case 生成模型。每次点击发送一次请求，可能产生模型费用。</p>`, {
      label: "生成候选 Case",
      submit: async () => {
        generation = { task: capture("cc-ai-task"), scenario: capture("cc-ai-scenario"), template: capture("cc-ai-template"),
          evaluation_scope: capture("cc-ai-scope"), case_type: capture("cc-ai-kind"), count: Number(capture("cc-ai-count")) };
        draftBatch = await api(root + "/cases/generate", generation);
        showGenerated();
      },
    });
  }

  function showGenerated() {
    dialog("编辑并确认生成结果", `<p class="subtle">模型 ${e(draftBatch.model)} · ${draftBatch.items.length} 道候选。核对任务与检查后确认入库。</p>
      ${draftBatch.items.map((item, index) => disclosure(item.title,
        area("cc-generated-" + index, "Case JSON", chr(item), 9, 'spellcheck="false"') +
        btn("重新生成这条", "regenerate", String(index), "button secondary"), true)).join("")}`, {
      label: "确认入库",
      submit: async () => {
        const items = readGenerated();
        await api(root + "/cases/import", items);
        await refreshAssets();
        $("center-dialog").close();
        setNotice("生成的 Case 已入库。");
      },
      command: async (command, dataId) => {
        if (command !== "regenerate") return false;
        const index = Number(dataId);
        const edited = readGenerated();
        const result = await api(root + "/cases/generate", { ...generation, count: 1, regenerate: edited[index] });
        edited[index] = result.items[0];
        draftBatch = { ...result, items: edited };
        showGenerated();
        return true;
      },
    });
  }

  function readGenerated() {
    return draftBatch.items.map((item, index) => {
      const edited = parse(capture("cc-generated-" + index), `第 ${index + 1} 道 Case`);
      if (!edited || typeof edited !== "object" || Array.isArray(edited)) throw new RequestError("Case 须为 JSON 对象。");
      return { ...edited, provenance: item.provenance };
    });
  }

  async function mineForm(current = null) {
    const runs = current ? [] : (await api("/runs?limit=100")).items.filter(run =>
      !["queued", "running"].includes(run.status) && ["external_http", "submitted", "mixed"].includes(run.data_kind));
    if (!current && !runs.length) {
      dialog("从离线运行提取样本", "<p>没有已保存的外部执行或提交记录。</p>");
      return;
    }
    const labelsByRun = Object.fromEntries(runs.map(run => [run.run_id, `${run.suite_title} · ${timeLabel(run.created_at)} · ${short(run.run_id)}`]));
    dialog("从离线运行提取样本", current ? `<p>Run ${e(current.run_id)} · ${e(current.case_id)} · 第 ${current.repeat_index + 1} 次执行</p>`
      : `${select("cc-mine-run", "运行", labelsByRun)}<div class="center-form-grid" id="cc-mine-trial"></div>`, {
      label: "提取到候选池",
      submit: async () => {
        const trial = current || { run_id: capture("cc-mine-run"), case_id: capture("cc-mine-case"),
          repeat_index: Number(capture("cc-mine-repeat")) - 1 };
        const row = await api(root + "/candidates", { source: "offline", ...trial });
        await openMined(row);
      },
    });
    if (current) return;
    const runField = $("cc-mine-run");
    const selectTrial = () => {
      const selected = runs.find(run => run.run_id === runField.value);
      const refs = Object.fromEntries(Object.entries(selected.case_versions || {}).map(([id, version]) => [id, `${id} · v${version}`]));
      const repeats = Object.fromEntries(Array.from({ length: selected.repeat_count || 1 }, (_, i) => [i + 1, `第 ${i + 1} 次`]));
      $("cc-mine-trial").innerHTML = (Object.keys(refs).length ? select("cc-mine-case", "Case", refs, undefined, "required")
        : input("cc-mine-case", "Case ID", "", "required")) + select("cc-mine-repeat", "执行次数", repeats);
    };
    runField.addEventListener("change", selectTrial);
    selectTrial();
  }

  function importRecord() {
    const example = { case: { case_id: "", title: "", input: "" },
      evidence: { output: null, trace: [], failure_reason: "" }, reference: {} };
    dialog("导入外部记录", `${select("cc-record-source", "样本来源", { manual: sources.manual, feedback: sources.feedback }, "manual")}
      <p class="subtle">提供任务 Case 和实际执行证据。reference 可填写 run_id、trial_id、trace_id 或来源说明 description。</p>
      <label class="stack">选择 JSON 文件<input id="cc-json-file" type="file" accept=".json,application/json"></label>
      ${area("cc-json-input", "或粘贴 JSON", "", 10, `spellcheck="false" placeholder="${e(chr(example))}"`)}`, {
      label: "加入候选池",
      submit: async () => {
        const payload = await importValue();
        if (!payload || typeof payload !== "object" || Array.isArray(payload)) throw new RequestError("外部记录须为 JSON 对象。");
        const row = await api(root + "/candidates", { ...payload, source: capture("cc-record-source") });
        await openMined(row);
      },
    });
  }

  async function openMined(row) {
    tab = "mining";
    candidateFilter = row.status;
    $("center-status-filter").value = candidateFilter;
    navigate("catalog");
    await refreshCandidates();
    showCandidate(row);
  }

  function showCandidate(row) {
    const { source, evidence, status, id, review, duplicates } = row;
    const pending = status === "pending";
    const traceRefs = evidence.trace_refs ?? (source.kind === "online" ? evidence.trace : []);
    const traceLinks = Array.isArray(traceRefs) ? traceRefs.filter(ref => ref?.agent_id && ref.trace_id).map(ref =>
      `<a class="text-link" data-candidate-trace href="${e(traceHref({ ...ref, snapshot_id: evidence.trace_snapshot_id }))}">${e(
        Number.isInteger(ref.turn_index) ? `第 ${ref.turn_index + 1} 轮 Trace` : `Trace ${short(ref.trace_id)}`
      )}</a>`).join("") : "";
    const draftSuites = Object.fromEntries(state.suites.filter(suite => suite.lifecycle === "draft")
      .map(suite => [suiteKey(suite), `${suite.title} · v${suite.suite_version}`]));
    const evidenceFields = [
      ["实际输入", evidence.input ?? evidence.turns], ["实际输出", evidence.output],
      ["Trace", evidence.trace], ["失败原因及执行状态", { failure_reason: evidence.failure_reason, error: evidence.error,
        execution: evidence.execution, case_status: evidence.case_status }],
      ["失败或证据不足的检查", evidence.checks?.filter?.(check => ["fail", "unknown"].includes(check?.status))],
    ];
    const issue = duplicates.length ? `<p class="center-duplicate">发现 ${duplicates.length} 条输入及环境相同的记录。${
      duplicates.slice(0, 5).map(match => e(match.candidate_id ? "候选 " + short(match.candidate_id) : match.case_id + "@" + match.case_version)).join("、")}</p>` : "";
    const reviewFields = pending ? `${caseFields(row.case)}<h3>审核</h3>${issue}
      ${select("cc-review-suite", "审核通过后加入的评测集草稿", { "": "仅入库", ...draftSuites }, "")}
      ${input("cc-review-note", "审核说明（驳回时必填）", "", 'maxlength="512"')}
      ${input("cc-review-duplicate", "重复样本保留理由（存在重复时必填）", "", 'maxlength="512"')}`
      : `${jsonDetails("审核后的 Case", row.case)}${jsonDetails("审核结果", review, true)}`;
    dialog(row.case.title, `<div class="center-summary">${stateBadge(status, reviewStates)}<span>${e(sources[source.kind])}</span>
      ${source.run_id ? `<span>Run ${meta(source.run_id)}</span>` : ""}${source.trial_id ? `<span>Trial ${meta(source.trial_id)}</span>` : ""}
      ${traceLinks || (source.trace_id ? `<span>Trace ${meta(source.trace_id)}</span>` : "")}</div>
      ${disclosure("原始样本证据", evidenceFields.filter(([, value]) => value !== undefined)
        .map(([name, value]) => jsonDetails(name, value)).join("") + jsonDetails("来源标识与说明", source), true)}
      ${reviewFields}`, {
      label: "审核通过并入库",
      actions: pending ? btn("驳回", "candidate-reject", "", "button secondary") +
        btn("保存清洗结果", "candidate-save", "", "button secondary") : "",
      submit: pending ? () => reviewCandidate("approve") : undefined,
      command: async (command) => {
        if (!["candidate-save", "candidate-reject"].includes(command)) return false;
        if (command === "candidate-save" && !$("center-form").reportValidity()) return true;
        await reviewCandidate(command === "candidate-save" ? "save" : "reject");
        return true;
      },
    });

    async function reviewCandidate(reviewAction) {
      const payload = { action: reviewAction, revision: row.revision };
      if (reviewAction !== "reject") payload.case = readCase(row.case);
      const note = capture("cc-review-note");
      if (note) payload.reason = note;
      if (reviewAction === "approve") {
        const duplicate = capture("cc-review-duplicate");
        if (duplicate) payload.duplicate_reason = duplicate;
        const target = capture("cc-review-suite");
        if (target) {
          const [suite_id, suite_version] = target.split("@");
          payload.suite = { suite_id, suite_version };
        }
      }
      const saved = await api(root + "/candidates/" + escId(id), payload, undefined, "PUT");
      await Promise.all([refreshAssets(), refreshCandidates()]);
      showCandidate(saved);
    }
  }

  $("center-suite-filters").innerHTML = input("center-scenario-filter", "业务场景", "", 'type="search"') +
    select("center-scope-filter", "评测范围", { "": "全部范围", ...scopes }, "") +
    select("center-kind-filter", "样本类型", { "": "全部类型", ...kinds }, "") +
    input("center-tag-filter", "标签", "", 'type="search"');
  $("center-suite-filters").addEventListener("input", renderSuites);
  $("center-mining-filters").innerHTML = select("center-status-filter", "审核状态", { "": "全部状态", ...reviewStates }, candidateFilter);
  $("center-mining-filters").addEventListener("change", () => {
    candidateFilter = capture("center-status-filter");
    action(refreshCandidates);
  });
  $("center-form").addEventListener("submit", event => {
    event.preventDefault();
    if (onSubmit) action(onSubmit, { target: "center-error" });
  });
  $("center-dialog").addEventListener("change", event => {
    if (event.target.id !== "cc-member-case") return;
    const id = event.target.value;
    $("cc-member-version").innerHTML = opts(versionOptions(id), versionsFor(id)[0]);
  });
  $("center-dialog").addEventListener("click", event => {
    if (event.target.closest("[data-candidate-trace]")) $("center-dialog").close();
  });

  document.addEventListener("click", event => {
    const button = event.target.closest("[data-center], [data-center-tab]");
    if (!button || state.busy || button.disabled) return;
    if (button.dataset.centerTab) {
      tab = button.dataset.centerTab;
      render();
      if (tab === "mining") action(refreshCandidates);
      return;
    }
    const command = button.dataset.center;
    const id = button.dataset.id;
    if (command === "run") {
      if ($("center-dialog").open) $("center-dialog").close();
      openRunForm(null, state.agents.length ? "external_http" : "records", byKey(id));
      return;
    }
    const needsModel = command === "regenerate";
    action(async () => {
      if ($("center-dialog").open && onCommand && await onCommand(command, id)) return;
      if (command === "create-suite" || command === "suite-edit") suiteEditor(byKey(id));
      if (command === "suite-detail") await showSuite(id);
      if (command === "suite-derive") {
        const suite = byKey(id);
        const path = root + "/suites/" + escId(suite.suite_id) + "/versions";
        dialog("从历史版本派生草稿", `<p>以 ${e(suite.title)} v${e(suite.suite_version)} 为基础，复制固定版本的 Case 和评测定义。</p>`, {
          label: "派生草稿", submit: async () => {
            const saved = await api(path, { base_version: suite.suite_version });
            await refreshAssets();
            await showSuite(suiteKey(saved));
          },
        });
      }
      if (command === "suite-publish") {
        const suite = byKey(id);
        dialog("发布并冻结评测集", `<p>发布 ${e(suite.title)} v${e(suite.suite_version)}，固定所有 Case 版本、检查和评测标准。</p>`, {
          label: "确认发布", submit: async () => {
            await api(suitePath(id) + "/publish", {});
            await refreshAssets();
            await showSuite(id);
          },
        });
      }
      if (command === "suite-diff") await showDiff(id, capture("cc-compare-base"));
      if (command === "suite-export") download(id, await api(suitePath(id) + "/export"));
      if (command === "import-suite" || command === "import-case") importDialog(command === "import-suite");
      if (command === "create-case") editCase();
      if (command === "generate") generatorForm();
      if (command === "case-detail" || command === "case-read-version") await showCase(id, command === "case-read-version" ? capture("cc-case-history") : undefined);
      if (["case-edit", "case-edit-version", "case-export"].includes(command)) {
        const [caseId, version] = id.split("@");
        const path = "/cases/" + escId(caseId);
        const item = await api(path + (version ? "?" + query({ version }) : ""));
        if (command === "case-export") download(`${caseId}@${item.definition.case_version}`, item.definition);
        else editCase(item.definition, item.frozen);
      }
      if (command === "import-record") importRecord();
      if (command === "mine-run") await mineForm();
      if (command === "mine-current") await mineForm({ run_id: state.report.run_id, case_id: state.detail.case_id, repeat_index: state.detailRepeat });
      if (command === "candidate") showCandidate(await api(root + "/candidates/" + escId(id)));
    }, { target: "center-error", progress: needsModel ? "正在重新生成这道 Case…" : undefined });
  });

  return { render };
})();

function renderCaseCenter() {
  caseCenterUI.render();
}

renderCaseCenter();
