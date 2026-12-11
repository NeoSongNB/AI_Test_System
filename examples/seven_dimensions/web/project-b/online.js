"use strict";

const onlineTabs = [
  ["monitor", "在线监控"], ["quality", "在线评测"], ["alerts", "异常管理"], ["patrol", "巡检管理"],
];
const onlineConfig = {
  policy: {path: "/sampling-policies", name: "抽样策略"},
  rule: {path: "/monitoring/rules", name: "监测规则"},
  patrol: {path: "/patrol-plans", name: "巡检计划"},
};
const onlineLabels = {
  ...labels, ok: "成功", error: "失败", timeout: "超时", cancelled: "已取消", complete: "完整",
  partial: "部分证据", collecting: "采集中", acknowledged: "已确认", recovered: "已恢复",
  closed: "已关闭", warning: "警告", critical: "严重", info: "提示", random: "随机", condition: "条件",
  anomaly: "异常优先", all: "全量", manual: "人工重评",
};
const ruleMetrics = {
  agent_failure_rate: "Agent 调用失败率", tool_failure_rate: "工具调用失败率", p95: "P95 耗时（毫秒）",
  tokens: "总 Token", cost: "总成本", trace_complete_rate: "Trace 采集完整率", exception_count: "指定异常次数",
  required_pass_rate: "必过项通过率", patrol_pass_rate: "巡检通过率",
};
const online = { tab: "monitor", filters: {}, offset: 0, active: false, request: 0, rows: {}, busy: false };
const onlineRoot = $("view-online");
const onlineDialog = $("online-dialog");
const nfmt = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 });
const onNumber = (value, suffix = "") => Number.isFinite(value) ? nfmt.format(value) + suffix : "未知";
const onPercent = (value) => onNumber(Number.isFinite(value) ? value * 100 : null, "%");
const onTime = (value) => timeLabel(typeof value === "number" ? value * 1000 : value);
const option = (value, text) => `<option value="${e(value)}">${e(text)}</option>`;
const onLabel = (value) => onlineLabels[value] || value || "未知";
const onBadge = (status) => badge(status, onLabel(status));
const onBtn = (title, action, id = "", style = "text-button") =>
  `<button type="button" class="${style}" data-online-action="${action}" data-id="${e(id)}">${e(title)}</button>`;

function onlineTable(title, headers, rows, description = "") {
  return `<section class="panel online-table">
    <div class="panel-heading"><div><h2>${e(title)}</h2>${description ? '<p>' + e(description) + '</p>' : ''}</div></div>
    ${rows.length ? `<div class="table-scroll"><table class="result-table"><thead><tr>${
      headers.map((value) => `<th scope="col">${e(value)}</th>`).join("")
    }</tr></thead><tbody>${rows.map((row) => `<tr>${row.map((value) => `<td>${value}</td>`).join("")}</tr>`).join("")}
    </tbody></table></div>` : '<p class="panel-note">当前筛选范围内暂无记录。</p>'}
  </section>`;
}

function onlineCards(cards) {
  return `<div class="online-cards">${cards.map(([title, value, meta]) => `<div class="panel online-card">
    <span>${e(title)}</span><strong>${e(value)}</strong>${meta ? '<small>' + e(meta) + '</small>' : ""}
  </div>`).join("")}</div>`;
}

const sampleText = (metric) => metric ? `有效 ${onNumber(metric.valid)} / ${onNumber(metric.population)} 条` : "";
const onlineRefHref = (ref) => {
  if (ref.run_id) return "#workbench?" + query({ run_id: ref.run_id });
  if (typeof traceHref === "function") return traceHref({ ...ref, source: ref.span_id ? ref.source || "sdk" : undefined });
  return "/api/v1/traces/" + escId(ref.agent_id) + "/" + escId(ref.trace_id);
};
const refLink = (ref, text) => `<a class="text-link" href="${e(onlineRefHref(ref))}">${
  e(text || (ref.run_id ? "打开 Run" : ref.span_id ? "查看 Span" : "查看 Trace"))
}</a>`;
const agentLink = (row) => `<a class="text-link" href="#agents?${e(query({ agent_id: row.agent_id }))}">${e(row.agent_id)}</a>`;

function onlineChart(title, rows, series, format) {
  const chartId = "online-chart-" + online.charts.length;
  online.charts.push({ chartId, rows, series, format });
  return `<section class="panel online-chart">
    <div class="panel-heading"><h2>${e(title)}</h2><div class="online-legend">${
      series.map(([name], index) => `<span data-line="${index}">${e(name)}</span>`).join("")
    }</div></div>
    <canvas id="${chartId}" role="img" aria-label="${e(title + '趋势，具体数值见数据明细')}"></canvas>
    <p class="panel-note online-chart-empty" hidden>该区间没有有效观测。</p>
    <details><summary>数据明细</summary><div class="table-scroll"><table class="result-table"><thead><tr>
      <th scope="col">时间</th>${series.map(([name]) => `<th scope="col">${e(name)}</th>`).join("")}</tr></thead>
      <tbody>${rows.slice(-48).map((row) => `<tr><td>${e(onTime(row.time))}</td>${
        series.map(([, value]) => `<td>${e(format(value(row)))}</td>`).join("")}</tr>`).join("")}</tbody>
    </table></div></details>
  </section>`;
}

function drawOnlineCharts() {
  for (const { chartId, rows, series, format } of online.charts || []) {
    const canvas = $(chartId);
    if (!canvas?.getClientRects().length) continue;
    const valid = rows.flatMap((row) => series.map(([, read]) => read(row))).filter(Number.isFinite);
    canvas.nextElementSibling.hidden = valid.length > 0;
    if (!valid.length) {
      canvas.hidden = true;
      continue;
    }
    canvas.hidden = false;
    const bounds = canvas.getBoundingClientRect();
    const ratio = devicePixelRatio || 1;
    canvas.width = Math.round(bounds.width * ratio);
    canvas.height = Math.round(bounds.height * ratio);
    const ctx = canvas.getContext("2d");
    ctx.scale(ratio, ratio);
    const left = 58, right = bounds.width - 12, top = 13, bottom = bounds.height - 28;
    const upper = Math.max(...valid, format === onPercent ? 1 : 0) || 1;
    const position = (index) => left + (right - left) * index / Math.max(rows.length - 1, 1);
    const y = (value) => bottom - value / upper * (bottom - top);
    ctx.font = "11px Microsoft YaHei UI, sans-serif";
    ctx.fillStyle = "#56677f";
    ctx.strokeStyle = "#e0e7f0";
    for (let step = 0; step <= 3; step++) {
      const value = upper * step / 3;
      ctx.fillText(format(value), 3, y(value) + 4, left - 8);
      ctx.beginPath();
      ctx.moveTo(left, y(value));
      ctx.lineTo(right, y(value));
      ctx.stroke();
    }
    const stamps = rows.length > 2 ? [0, Math.floor(rows.length / 2), rows.length - 1] : rows.map((_, index) => index);
    for (const index of stamps) {
      ctx.textAlign = index === 0 ? "left" : index === rows.length - 1 ? "right" : "center";
      ctx.fillText(onTime(rows[index].time), position(index), bottom + 20);
    }
    series.forEach(([, read], seriesIndex) => {
      ctx.strokeStyle = ctx.fillStyle = ["#2859d6", "#a93439", "#166b4f"][seriesIndex];
      ctx.lineWidth = 2;
      let connected = false;
      ctx.beginPath();
      rows.forEach((row, index) => {
        const value = read(row);
        if (!Number.isFinite(value)) {
          connected = false;
          return;
        }
        if (connected) ctx.lineTo(position(index), y(value));
        else ctx.moveTo(position(index), y(value));
        connected = true;
      });
      ctx.stroke();
      const dots = rows.map((row, index) => [read(row), index]).filter(([value]) => Number.isFinite(value));
      if (dots.length <= 25) for (const [value, index] of dots) {
        ctx.beginPath();
        ctx.arc(position(index), y(value), 2.6, 0, Math.PI * 2);
        ctx.fill();
      }
    });
  }
}

function renderMonitoring(data) {
  const overview = data.overview;
  const headings = ["名称", "调用数", "成功率", "平均耗时", "输入 Token", "输出 Token", "成本", "超时", "异常类型", "证据"];
  const parts = (title, rows) => onlineTable(title, headings, rows.map((row) => [
    e(row.name), e(onNumber(row.count)), e(onPercent(row.success_rate.value)), e(onNumber(row.average_duration.value, " ms")),
    e(onNumber(row.input_tokens.value)), e(onNumber(row.output_tokens.value)),
    e(onNumber(row.cost.value, " " + (row.currency || ""))), e(onNumber(row.timeout_count)),
    e(Object.entries(row.exceptions).map(([name, count]) => name + " " + count).join("、") || "—"),
    row.trace_refs.at(-1) ? refLink(row.trace_refs.at(-1), "下钻") : "—",
  ]));
  return (overview.collector_available ? "" : '<p class="notice" role="status">正式 Trace Collector 尚未连接。</p>') +
    onlineCards([
      ["调用总数", onNumber(overview.count), `${onNumber(overview.active_agents)} 个活跃 Agent`],
      ["调用成功率", onPercent(overview.success_rate.value), sampleText(overview.success_rate)],
      ["P95 耗时", onNumber(overview.p95.value, " ms"), sampleText(overview.p95)],
      ["Token 消耗", onNumber(overview.tokens.value), sampleText(overview.tokens)],
      ["总成本", onNumber(overview.cost.value, " " + (overview.currency || "")), sampleText(overview.cost)],
      ["异常数量", onNumber(overview.alert_count), `调用失败 ${onNumber(overview.failure_count)} 次`],
    ]) +
    `<div class="online-chart-grid">${
      onlineChart("调用量", data.series, [["调用数", (r) => r.count]], onNumber) +
      onlineChart("调用状态", data.series, [["成功率", (r) => r.success_rate.value], ["失败率", (r) => r.failure_rate.value]], onPercent) +
      onlineChart("P95 耗时（毫秒）", data.series, [["P95", (r) => r.p95.value]], onNumber) +
      onlineChart("Token 消耗", data.series, [["Token", (r) => r.tokens.value]], onNumber) +
      onlineChart("成本", data.series, [["成本", (r) => r.cost.value]], onNumber)
    }</div>` +
    onlineTable("采集质量", ["任务分组", "任务完成率", "完整率", "部分采集率", "全量采集覆盖", "Span 数", "平均上报延迟", "重复记录", "冲突上报", "缺少输入 / 输出"], [[
      e(onNumber(overview.task_count)), e(onPercent(overview.completion_rate)), e(onPercent(overview.complete_rate)),
      e(onPercent(overview.partial_rate)), e(onPercent(overview.collection_coverage)), e(onNumber(overview.span_count)),
      e(onNumber(overview.report_delay_ms.value, " ms")), e(onNumber(overview.duplicate_upload_records)),
      e(onNumber(overview.conflicting_batches)), e(onNumber(overview.missing.input || 0) + " / " + onNumber(overview.missing.output || 0)),
    ]]) +
    onlineTable("Agent 运行", ["Agent", "版本", "调用数", "失败率", "平均耗时", "P50", "P99", "次 / 秒", "证据"],
      data.agents.map((row) => [agentLink(row), e(row.agent_version), e(row.count), e(onPercent(row.failure_rate.value)),
        ...[row.average_duration, row.p50, row.p99].map((metric) => e(onNumber(metric.value, " ms"))),
        e(onNumber(row.throughput)), refLink(row.trace_refs.at(-1))])) +
    parts("模型调用", data.models) + parts("Skill 调用", data.skills) + parts("Tool 调用", data.tools) +
    onlineTable("异常样本", ["Agent", "调用状态", "异常类型", "证据状态", "Trace"], data.anomalies.map((row) => [
      agentLink(row), onBadge(row.status), e(row.exception || "—"), onBadge(row.collection_status), refLink(row),
    ]));
}

function renderQuality(summary, listing, policies) {
  online.rows.policy = Object.fromEntries(policies.items.map((row) => [row.id, row]));
  return onlineCards([
    ["已抽样", onNumber(summary.sampled)], ["已评测", onNumber(summary.evaluated)],
    ["样本通过率", onPercent(summary.pass_rate), summary.groups.length > 1 ? "按策略查看结果" : ""],
    ["可判定覆盖率", onPercent(summary.decidable_coverage)],
    ["待人工复核", onNumber(summary.pending_review)], ["Bad Case 候选", onNumber(summary.bad_candidates)],
  ]) + onlineTable("抽样口径", ["策略", "版本", "来源", "样本数", "通过率", "失败率", "未知占比", "必过项通过率", "最近抽中 / 符合条件"],
    summary.groups.map((row) => [e(online.rows.policy[row.policy_id]?.name || short(row.policy_id)), e(row.policy_revision),
      e(onLabel(row.source)), e(row.count), e(onPercent(row.pass_rate)), e(onPercent(row.fail_rate)),
      e(onPercent(row.unknown_rate)), e(onPercent(row.required_pass_rate)),
      row.latest_scan ? e(row.latest_scan.selected + " / " + row.latest_scan.eligible) : "—"]),
    "通过率按已评测样本统计。抽样分母为最近扫描窗内可见的合格任务。") +
    onlineChart("样本评测趋势", summary.series, [["样本通过率", (r) => r.pass_rate], ["可判定覆盖率", (r) => r.decidable_coverage]], onPercent) +
    onlineTable("按 Agent 和版本", ["Agent", "版本", "样本数", "通过数", "失败数", "可判定覆盖率"],
      summary.agents.map((row) => [agentLink(row), e(row.agent_version), e(row.count), e(row.statuses.pass),
        e(row.statuses.fail), e(onPercent(row.decidable_coverage))])) +
    onlineTable("Rubric 通过与失败分布", ["Rubric", "通过率", "失败数", "未知数", "覆盖率"], summary.rubrics.map((row) =>
      [e(row.id), e(onPercent(row.pass_rate)), e(row.statuses.fail || 0), e(row.statuses.unknown || 0), e(onPercent(row.decidable_coverage))])) +
    onlineTable("评测记录", ["Agent", "版本", "任务类型", "策略 / 版本", "Evaluator", "判定", "证据", "耗时", "评测时间", "操作"],
      listing.items.map((row) => [agentLink(row), e(row.agent_version), e(row.task_type || "—"),
        e(`${online.rows.policy[row.policy_id]?.name || short(row.policy_id)} / ${row.policy_revision}`),
        `<span title="${e(row.evaluator_version)}">${e(short(row.evaluator_version))}</span>`,
        onBadge(row.quality || row.status), onBadge(row.evidence_status), e(onNumber(row.duration_ms, " ms")),
        e(onTime(row.completed_at || row.created_at)), onBtn("详情", "evaluation", row.evaluation_id)])) +
    onlinePagination(listing);
}

function onlinePagination(listing) {
  return listing.total <= listing.limit ? "" : `<div class="toolbar online-pages">
    ${listing.offset > 0 ? onBtn("上一页", "previous", "", "button secondary") : ""}
    <span>${listing.offset + 1}–${Math.min(listing.total, listing.offset + listing.limit)} / ${listing.total}</span>
    ${listing.offset + listing.limit < listing.total ? onBtn("下一页", "next", "", "button secondary") : ""}
    </div>`;
}

function renderAlerts(listing, rules) {
  online.rows.rule = Object.fromEntries(rules.items.map((row) => [row.id, row]));
  return onlineTable("异常事件", ["异常", "严重程度", "Agent", "触发指标", "实际值", "阈值", "状态", "发生时间", "操作"],
    listing.items.map((row) => [e(row.name), onBadge(row.severity), agentLink(row), e(ruleMetrics[row.metric]),
      e(onNumber(row.actual_value)), e(onNumber(row.threshold)), onBadge(row.status === "pending" ? "待处理" : row.status),
      e(onTime(row.triggered_at)), onBtn("详情", "alert", row.alert_id)])) + onlinePagination(listing) +
    onlineTable("监测规则", ["名称", "指标", "窗口", "最小样本", "状态", "操作"],
      rules.items.map((row) => [e(row.name), e(ruleMetrics[row.metric]), e(row.window_minutes + " 分钟"),
        e(row.minimum_samples), e(row.enabled ? "已启用" : "已停用"), onBtn("编辑", "edit-rule", row.id)]));
}

function renderPatrol(listing) {
  online.rows.patrol = Object.fromEntries(listing.items.map((row) => [row.id, row]));
  return onlineTable("巡检计划", ["计划", "Agent / 版本", "测试集版本", "Evaluator", "周期", "最近执行", "下次执行", "状态", "操作"],
    listing.items.map((row) => [e(row.name), agentLink(row) + " / " + e(row.agent_version),
      e(row.suite_id + " / " + row.suite_version), `<span title="${e(row.evaluator_version)}">${e(short(row.evaluator_version))}</span>`,
      e(row.interval_minutes + " 分钟"), row.last_execution ? onBadge(row.last_execution.status) : "—",
      e(onTime(row.next_execution)), e(row.enabled ? "已启用" : "已停用"),
      `<div class="online-row-actions">${onBtn("编辑", "edit-patrol", row.id)}${onBtn("立即执行", "run-patrol", row.id)}${
        onBtn("历史", "patrol-history", row.id)}</div>`]));
}

function onlineTop() {
  $("online-tabs").innerHTML = onlineTabs.map(([value, title]) => `<button type="button" class="online-tab"
    aria-pressed="${online.tab === value}" data-online-action="tab" data-id="${value}">${title}</button>`).join("");
  $("online-primary").innerHTML = {
    monitor: onBtn("导入运行记录", "import-online", "", "button secondary"), quality: onBtn("抽样策略", "policies", "", "button secondary"),
    alerts: onBtn("新建规则", "edit-rule", "", "button primary"),
    patrol: onBtn("新建巡检", "edit-patrol", "", "button primary"),
  }[online.tab];
  $("online-filters").hidden = online.tab === "patrol";
  for (const filter of onlineRoot.querySelectorAll("[data-monitor-filter]")) filter.hidden = online.tab !== "monitor";
}

async function onlineRefresh() {
  if (!online.active || online.busy || document.hidden) return;
  online.busy = true;
  const request = ++online.request;
  const tab = online.tab;
  $("online-refreshing").hidden = false;
  const values = Object.fromEntries(Object.entries(online.filters).filter(([, value]) => value));
  const { range = "24", ...filters } = values;
  const interval = range === "custom" ? { start: filters.start && new Date(filters.start).toISOString(),
    end: filters.end && new Date(filters.end).toISOString() } : { start: new Date(Date.now() - Number(range) * 3600000).toISOString() };
  for (const key of ["start", "end"]) delete filters[key];
  const common = { ...Object.fromEntries(Object.entries(interval).filter(([, value]) => value)),
    ...Object.fromEntries(Object.entries(filters).filter(([key]) => ["agent_id", "agent_version"].includes(key))) };
  const quality = { ...common, ...(filters.environment_id && { environment_id: filters.environment_id }) };
  const listing = { offset: online.offset, limit: 15 };
  try {
    let result;
    if (tab === "monitor") {
      result = await api("/monitoring/dashboard?" + query({ ...common, ...filters, grain: filters.grain || "hour" }));
    } else if (tab === "quality") {
      result = await Promise.all([
        api("/online-evaluations/summary?" + query(quality)), api("/online-evaluations?" + query({ ...quality, ...listing })),
        api("/sampling-policies?limit=100"),
      ]);
    } else if (tab === "alerts") {
      result = await Promise.all([api("/monitoring/alerts?" + query({ ...common, ...listing })),
        api("/monitoring/rules?limit=100")]);
    } else {
      result = await api("/patrol-plans?limit=100");
    }
    if (request !== online.request || !online.active) return;
    online.charts = [];
    $("online-body").innerHTML = { monitor: () => renderMonitoring(result), quality: () => renderQuality(...result),
      alerts: () => renderAlerts(...result), patrol: () => renderPatrol(result) }[tab]();
    $("online-error").hidden = true;
    drawOnlineCharts();
  } catch (error) {
    if (request === online.request) onlineError(error);
  } finally {
    if (request === online.request) {
      online.busy = false;
      $("online-refreshing").hidden = true;
    }
  }
}

function onlineError(error) {
  const target = !onlineDialog.open ? $("online-error") : $("online-dialog-error");
  target.hidden = false;
  target.textContent = error.message;
}

function onlineActivate(active) {
  if (online.active === active) return;
  online.active = active;
  if (active) {
    onlineTop();
    onlineRefresh();
    api("/agents?limit=100").then(({ items }) => {
      const picker = $("online-agent");
      const old = picker.value;
      picker.innerHTML = option("", "全部 Agent") + items.map((row) => option(row.agent_id, row.name + " / " + row.agent_id)).join("");
      picker.value = old;
    }).catch(onlineError);
  } else {
    online.request++;
    online.busy = false;
  }
}
function onlineModal(title, body) {
  $("online-dialog-title").textContent = title;
  $("online-dialog-error").hidden = true;
  $("online-dialog-content").innerHTML = body;
  if (!onlineDialog.open) onlineDialog.showModal();
}

const ofield = (title, name, value, type = "text", attrs = "") =>
  `<label>${e(title)}<input name="${name}" type="${type}" value="${e(value ?? "")}" ${attrs}></label>`;
const oselect = (title, name, items, id = "") =>
  `<label>${e(title)}<select name="${name}" ${id ? 'id="' + id + '"' : ""}>${
    items.map(([value, name]) => option(value, name)).join("")
  }</select></label>`;
const ocheck = (title, name, checked = false, extra = "") =>
  `<label class="online-check"><input type="checkbox" name="${name}" ${checked ? "checked" : ""} ${extra}> ${e(title)}</label>`;

async function configEditor(kind, id) {
  const current = online.rows[kind]?.[id] || {};
  const condition = current.filters || {};
  const evaluator = current.evaluator || current;
  let configs = "";
  let agents = [];
  let suites = [];
  if (kind !== "rule") {
    const results = await Promise.all([api("/agents?limit=100"), api("/case-center/suites?lifecycle=published&limit=100")]);
    agents = results[0].items;
    suites = results[1].items;
    configs = oselect("Agent", "agent_id", [["", "选择 Agent"], ...agents.map((row) => [row.agent_id, row.name + " / " + row.agent_id])]) +
      oselect("已发布测试集", "suite", [["", "选择测试集版本"], ...suites.map((row) => [
        row.suite_id + "@" + row.suite_version, (row.title || row.name) + " / v" + row.suite_version,
      ])]);
  }
  if (kind === "policy") {
    const versions = await publishedEvaluatorVersions();
    configs += oselect("独立评测标准（可选）", "evaluator_version_id", [["", "使用所选 Case 内标准"], ...versions.map(row => [row.version_id, row.title + " / v" + row.version])]) +
      oselect("评测规则来源", "case_id", [["", "请先选择测试集版本"]], "online-case") +
      oselect("抽样方式", "mode", ["random", "condition", "anomaly", "all"].map((value) => [value, onLabel(value)])) +
      ofield("抽样比例（0–1）", "ratio", current.ratio, "number", 'step="any" min="0.00001" max="1" placeholder="随机默认 0.05"') +
      ofield("每小时上限", "hourly_limit", current.hourly_limit ?? 25, "number", 'min="1" max="250" required') +
      ofield("每日上限", "daily_limit", current.daily_limit ?? 100, "number", 'min="1" max="2000" required') +
      ofield("评测超时（毫秒）", "timeout_ms", current.timeout_ms ?? 5000, "number", 'min="10" max="60000" required') +
      ofield("回看时长（小时）", "lookback_hours", current.lookback_hours ?? 24, "number", 'min="1" max="168" required') +
      ofield("Agent 版本列表（逗号分隔）", "filter_versions", condition.versions?.join(",")) +
      ofield("任务类型", "filter_task_type", condition.task_type) +
      ofield("环境", "filter_environment_id", condition.environment_id) +
      ofield("Skill", "filter_skill", condition.skill) + ofield("Tool", "filter_tool", condition.tool) +
      oselect("执行状态", "filter_status", [["", "全部"], ...["ok", "error", "timeout", "cancelled"].map((v) => [v, onLabel(v)])]) +
      ofield("异常类型", "filter_exception", condition.exception) +
      ofield("最小耗时（毫秒）", "filter_min_ms", condition.min_ms, "number", 'min="0" step="any"') +
      ofield("最大耗时（毫秒）", "filter_max_ms", condition.max_ms, "number", 'min="0" step="any"') +
      ofield("最小 Token", "filter_min_tokens", condition.min_tokens, "number", 'min="0" step="any"') +
      ofield("最大 Token", "filter_max_tokens", condition.max_tokens, "number", 'min="0" step="any"') +
      ocheck("自动生成候选", "auto_candidate", current.auto_candidate);
  } else if (kind === "rule") {
    configs = oselect("目标指标", "metric", Object.entries(ruleMetrics).filter(([metric]) => metric !== "patrol_pass_rate")) +
      oselect("比较条件", "operator", [["gt", ">"], ["gte", "≥"], ["lt", "<"], ["lte", "≤"]]) +
      ofield("阈值（比例用 0–1）", "threshold", current.threshold ?? .2, "number", 'min="0" step="any" required') +
      ofield("监测窗口（分钟）", "window_minutes", current.window_minutes ?? 5, "number", 'min="1" max="1440" required') +
      ofield("最小有效样本量", "minimum_samples", current.minimum_samples ?? 5, "number", 'min="1" required') +
      ofield("连续触发窗口数", "consecutive", current.consecutive ?? 1, "number", 'min="1" max="30" required') +
      ofield("冷却时间（分钟）", "cooldown_minutes", current.cooldown_minutes ?? 15, "number", 'min="0" required') +
      oselect("严重程度", "severity", [["warning", "警告"], ["critical", "严重"], ["info", "提示"]]) +
      ofield("Agent ID", "filter_agent_id", condition.agent_id) +
      ofield("Agent 版本", "filter_agent_version", condition.agent_version) +
      ofield("环境", "filter_environment_id", condition.environment_id) +
      ofield("Tool（工具规则）", "filter_tool", condition.tool) +
      ofield("异常类型（异常计数）", "filter_exception", condition.exception) +
      ofield("币种（成本规则）", "filter_currency", condition.currency) +
      ofield("策略 ID（必过项规则）", "filter_policy_id", condition.policy_id);
  } else {
    configs += ofield("Agent 配置版本", "agent_version", current.agent_version || 1, "text", "required") +
      oselect("隔离环境", "environment_id", [["sandbox", "沙箱"], ["test", "测试"]]) +
      ofield("周期（分钟）", "interval_minutes", current.interval_minutes ?? 60, "number", 'min="1" max="10080" required') +
      ofield("运行时长上限（秒）", "timeout_seconds", current.timeout_seconds ?? 600, "number", 'min="1" max="3600" required') +
      ofield("巡检通过率阈值（0–1）", "threshold", current.threshold ?? 1, "number", 'min="0" max="1" step="any" required') +
      ocheck("已授权在上述隔离环境执行", "authorized", current.authorized, "required");
  }
  onlineModal((id ? "编辑" : "新建") + onlineConfig[kind].name, `<form id="online-config" class="stack">
    <div class="online-form-grid">${ofield("名称", "name", current.name, "text", 'required maxlength="128"')}
    ${configs}${ocheck("启用", "enabled", current.enabled)}</div>
    <div class="toolbar"><button class="button primary" type="submit">保存</button>
    ${id ? onBtn("取消编辑", "modal-close", "", "button secondary") : ""}</div>
  </form>`);
  const form = $("online-config");
  for (const field of form.querySelectorAll("select")) {
    const value = field.name === "suite" ? evaluator.suite_id && evaluator.suite_id + "@" + evaluator.suite_version :
      field.name === "evaluator_version_id" ? evaluator.evaluator_version_id :
      field.name === "filter_status" ? condition.status : current[field.name];
    if (value) field.value = value;
  }
  if (kind === "policy") {
    const suite = form.elements.suite;
    const loadCases = async (selected, caseId) => {
      if (!selected) {
        $("online-case").innerHTML = option("", "请先选择测试集版本");
        return;
      }
      const [suiteId, version] = selected.split("@");
      const { items } = await api("/suites/" + escId(suiteId) + "/versions/" + escId(version) + "/cases?limit=100");
      if (!form.isConnected || suite.value !== selected) return;
      form.elements.case_id.innerHTML = option("", "选择声明式规则所在 Case") +
        items.map((row) => option(row.case_id, row.title || row.case_id)).join("");
      form.elements.case_id.required = true;
      if (caseId) form.elements.case_id.value = caseId;
    };
    suite.addEventListener("change", () => loadCases(suite.value).catch(onlineError));
    await loadCases(suite.value, evaluator.case_id);
  }
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const payload = {};
    const filters = {};
    for (const field of form.elements) {
      if (!field.name || ["suite", "case_id", "evaluator_version_id"].includes(field.name)) continue;
      const value = field.type === "checkbox" ? field.checked : field.type === "number" ? field.valueAsNumber : field.value.trim();
      if (value === "" || Number.isNaN(value)) continue;
      if (field.name === "filter_versions") filters.versions = value.split(",").map((part) => part.trim()).filter(Boolean);
      else if (field.name.startsWith("filter_")) filters[field.name.slice(7)] = value;
      else payload[field.name] = value;
    }
    if (kind !== "patrol") payload.filters = filters;
    if (kind !== "rule") {
      if (!form.elements.suite.value) return onlineError(new Error("请选择已发布测试集版本。"));
      const [suite_id, suite_version] = form.elements.suite.value.split("@");
      if (kind === "policy") {
        payload.evaluator = { suite_id, suite_version, case_id: form.elements.case_id.value };
        if (form.elements.evaluator_version_id.value) payload.evaluator.evaluator_version_id = form.elements.evaluator_version_id.value;
      }
      else Object.assign(payload, { suite_id, suite_version });
    }
    if (id) payload.revision = current.revision;
    if (kind === "policy" && payload.ratio === undefined) payload.ratio = payload.mode === "random" ? .05 : 1;
    const submit = form.querySelector('button[type="submit"]');
    submit.disabled = true;
    try {
      await api(onlineConfig[kind].path + (id ? "/" + id : ""), payload, crypto.randomUUID(), id ? "PATCH" : "POST");
      onlineDialog.close();
      await onlineRefresh();
    } catch (error) {
      onlineError(error);
    } finally {
      submit.disabled = false;
    }
  });
}

function openOnlineImport() {
  onlineModal("导入真实运行记录", `<form id="online-import-form" class="stack">
    <div class="online-form-grid">
      <label>ExecutionRecord JSON<input name="file" type="file" accept=".json,application/json" required></label>
      ${ocheck("已确认来自真实业务", "confirmed_real", false, "required")}
    </div>
    <p id="online-import-status" class="subtle" role="status"></p>
    <div class="toolbar"><button type="submit" class="button primary">校验并预览</button></div>
  </form>`);
  const form = $("online-import-form");
  let checked = false;
  form.addEventListener("change", () => {
    checked = false;
    form.querySelector("button").textContent = "校验并预览";
    $("online-import-status").textContent = "";
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const submit = form.querySelector("button");
    submit.disabled = true;
    try {
      const file = form.elements.file.files[0];
      if (file.size > 1024 * 1024) throw new Error("请选择不超过 1 MiB 的 JSON 文件。");
      const payload = JSON.parse((await file.text()).replace(/^\uFEFF/, ""));
      payload.confirmed_real = form.elements.confirmed_real.checked;
      const preview = await api("/online-executions/import" + (checked ? "" : "/validate"), payload);
      if (checked) {
        onlineDialog.close();
        await onlineRefresh();
      } else {
        $("online-import-status").textContent = "已校验 " + preview.items.length + " 条。确认后保存到 Trace 中心。";
        submit.textContent = "确认导入";
        checked = true;
      }
    } catch (error) {
      onlineError(error);
    } finally {
      submit.disabled = false;
    }
  });
}

async function openOnlineEvaluation(id) {
  const row = await api("/online-evaluations/" + id);
  const refs = row.trace_refs.map((ref) => refLink(ref)).join(" ");
  const commands = [
    ["重新评分", "rescore", !["pending", "running"].includes(row.status)],
    ["提交人工复核", "review", row.status === "completed" && !row.review_id],
    ["加入 Case 候选池", "case-candidate", row.status === "completed" && !row.candidate_id],
    ["取消评测", "cancel", row.status === "pending"],
  ];
  onlineModal("在线评测详情", onlineCards([
    ["评测 ID", short(row.evaluation_id)], ["运行状态", onLabel(row.execution_status)],
    ["评测判定", onLabel(row.quality || row.status)], ["证据状态", onLabel(row.evidence_status)],
  ]) + `<div class="toolbar online-detail-bar">${refs}${commands.filter((item) => item[2]).map(([name, command]) =>
    onBtn(name, "evaluation-" + command, id, "button secondary")).join("")}
  ${row.rescore_policy_revision ? `<button type="button" class="button secondary"
    data-online-action="evaluation-rescore-policy" data-id="${e(id)}" data-revision="${row.rescore_policy_revision}">
    用策略 v${row.rescore_policy_revision} 重新评分</button>` : ""}
  ${row.parent_id ? onBtn("查看原评测", "evaluation", row.parent_id, "button secondary") : ""}
  ${row.review_id && row.review_status !== "unavailable" ? onBtn(
    row.review_status === "reviewed" ? "查看人工复核" : "前往 Evaluator 复核", "evaluation-open-review", row.review_id, "button secondary") : ""}
  </div>
  ${row.candidate_id ? '<p class="panel-note">已加入 Case 候选池</p>' : ""}
  ${row.error ? '<p class="notice error">' + e(row.error) + '</p>' : ""}
  ${onlineTable("Rubric 结果", ["检查项", "判定", "原因", "证据"], (row.rubric_results || []).map((item) =>
    [e(item.check_id), onBadge(item.status), e(item.reason), (item.trace_refs || []).map((ref) => refLink(ref)).join(" ")]))}
  <details class="online-json"><summary>证据快照与版本</summary><pre>${e(JSON.stringify({
    policy_revision: row.policy_revision, evaluator_version: row.evaluator_version,
    evidence_snapshot_id: row.evidence_snapshot_id, ...row.evidence,
  }, null, 2))}</pre></details>`);
}

async function openOnlineAlert(id) {
  const row = await api("/monitoring/alerts/" + id);
  const controls = row.status === "closed" ? "" :
    (row.status === "pending" ? onBtn("确认异常", "alert-acknowledge", id, "button primary") : "") +
    onBtn("关闭异常", "alert-close", id, "button secondary");
  onlineModal(row.name, onlineCards([
    ["状态", onLabel(row.status === "pending" ? "待处理" : row.status)], ["实际值", onNumber(row.actual_value)],
    ["阈值", onNumber(row.threshold)], ["有效样本", onNumber(row.sample_count)],
  ]) + `<div class="toolbar online-detail-bar">${agentLink(row)}${controls}</div>` +
    onlineTable("相关证据", ["标识", "证据", "操作"], row.evidence_refs.map((ref) => [
      e(short(ref.span_id || ref.trace_id || ref.run_id)), refLink(ref),
      ref.trace_id ? `<button class="text-button" type="button" data-online-action="alert-candidate" data-id="${e(id)}"
        data-agent="${e(ref.agent_id)}" data-trace="${e(ref.trace_id)}">提交候选</button>` : "—",
    ])) + onlineTable("处理记录", ["状态", "时间"], row.history.map((item) => [e(onLabel(item.action)), e(onTime(item.time))])));
}

async function openPatrolHistory(id) {
  const { items } = await api("/patrol-plans/" + id + "/executions?limit=100");
  onlineModal("巡检执行历史", onlineTable("执行记录", ["调度时间", "状态", "通过率", "Run", "报告"],
    items.map((job) => [e(onTime(job.scheduled_at)), onBadge(job.status), e(onPercent(job.pass_rate)),
      job.run_id ? refLink(job, short(job.run_id)) : "—", job.report_url ?
        `<a class="text-link" target="_blank" rel="noopener" href="${e(job.report_url)}">查看报告</a>` : "—"])));
}

async function onlineClick(event) {
  const button = event.target.closest("[data-online-action]");
  if (!button) return;
  const { onlineAction: action, id } = button.dataset;
  button.disabled = true;
  try {
    if (action === "tab") {
      online.tab = id;
      online.offset = 0;
      online.request++;
      online.busy = false;
      $("online-body").replaceChildren();
      onlineTop();
      await onlineRefresh();
    } else if (action === "refresh") await onlineRefresh();
    else if (action === "modal-close") onlineDialog.close();
    else if (action === "import-online") openOnlineImport();
    else if (action === "next" || action === "previous") {
      online.offset += action === "next" ? 15 : -15;
      await onlineRefresh();
    } else if (action === "policies") {
      const { items } = await api("/sampling-policies?limit=100");
      online.rows.policy = Object.fromEntries(items.map((row) => [row.id, row]));
      onlineModal("抽样策略", `<div class="toolbar">${onBtn("新建策略", "edit-policy", "", "button primary")}</div>` +
        onlineTable("策略列表", ["名称", "策略 ID", "Agent", "方式", "版本", "状态", "操作"], items.map((row) =>
          [e(row.name), e(row.id), e(row.agent_id), e(onLabel(row.mode)), e(row.revision),
            e(row.enabled ? "已启用" : "已停用"), onBtn("编辑", "edit-policy", row.id)])));
    } else if (action.startsWith("edit-")) await configEditor(action.slice(5), id);
    else if (action === "evaluation") await openOnlineEvaluation(id);
    else if (action === "evaluation-open-review") {
      onlineDialog.close();
      navigate("evaluator");
      await evaluatorActivate.openOnlineReview(id);
    } else if (action === "evaluation-rescore-policy") {
      const result = await api("/online-evaluations/" + id + "/rescore",
        { policy_revision: Number(button.dataset.revision) }, crypto.randomUUID());
      await openOnlineEvaluation(result.evaluation_id);
      await onlineRefresh();
    } else if (action.startsWith("evaluation-")) {
      await api("/online-evaluations/" + id + "/" + action.slice(11), {}, crypto.randomUUID());
      await openOnlineEvaluation(id);
      await onlineRefresh();
    } else if (action === "alert") await openOnlineAlert(id);
    else if (action.startsWith("alert-")) {
      const suffix = action === "alert-candidate" ? "case-candidate" : action.slice(6);
      const data = action === "alert-candidate" ? { agent_id: button.dataset.agent, trace_id: button.dataset.trace } : {};
      await api("/monitoring/alerts/" + id + "/" + suffix, data, crypto.randomUUID());
      if (suffix === "case-candidate") button.textContent = "已加入候选";
      else await openOnlineAlert(id);
      await onlineRefresh();
    } else if (action === "run-patrol") {
      await api("/patrol-plans/" + id + "/run", {}, crypto.randomUUID());
      await openPatrolHistory(id);
    } else if (action === "patrol-history") await openPatrolHistory(id);
  } catch (error) {
    onlineError(error);
  } finally {
    button.disabled = false;
  }
}

onlineRoot.addEventListener("click", onlineClick);
onlineDialog.addEventListener("click", (event) => {
  if (event.target.closest("a[href^='#']")) onlineDialog.close();
  onlineClick(event);
});
$("online-filters").addEventListener("submit", (event) => {
  event.preventDefault();
  online.filters = Object.fromEntries(new FormData(event.target));
  online.offset = 0;
  onlineRefresh();
});
$("online-range").addEventListener("change", (event) => {
  for (const field of onlineRoot.querySelectorAll("[data-online-custom]")) {
    field.hidden = event.target.value !== "custom";
    field.querySelector("input").required = !field.hidden;
  }
});
new ResizeObserver(drawOnlineCharts).observe($("online-body"));
document.addEventListener("visibilitychange", () => { if (!document.hidden) onlineRefresh(); });
setInterval(() => {
  const focused = document.activeElement;
  if (!onlineDialog.open && !($("online-body").contains(focused))) onlineRefresh();
}, 15000);
onlineActivate(state.view === "online");
