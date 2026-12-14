/* Browser acceptance for the workbench, using a separate Python Mock process. */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { existsSync } from "node:fs";
import { mkdir, mkdtemp, readFile, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { once } from "node:events";
import { createServer } from "node:http";
import { setTimeout as pause } from "node:timers/promises";

const output = resolve(process.argv[2] || "reports/phase2-verification");
const dataRoot = join(output, "data");
const profile = await mkdtemp(join(tmpdir(), "phase2-chrome-"));
const python = process.env.PROJECT_B_TEST_PYTHON || "python";
const chrome = process.env.PROJECT_B_TEST_CHROME ||
  (process.platform === "win32" ? "C:/Program Files/Google/Chrome/Application/chrome.exe" : "chromium");
const children = [];
let socket;

async function waitFor(probe, description) {
  const expires = Date.now() + 20000;
  do {
    const value = await probe();
    if (value) return value;
    await pause(80);
  } while (Date.now() < expires);
  throw new Error("Timed out waiting for " + description);
}

async function start(file, args, env = {}) {
  const child = spawn(python, ["-u", file, ...args], { env: { ...process.env, ...env, PYTHONUTF8: "1" } });
  children.push(child);
  let stdout = "";
  let stderr = "";
  let failure = "";
  child.stdout.on("data", (chunk) => { stdout += chunk; });
  child.stderr.on("data", (chunk) => { stderr += chunk; });
  child.on("error", (error) => { failure = error.message; });
  const url = await waitFor(() => {
    if (child.exitCode !== null || failure) throw new Error(failure || stderr || "Server exited");
    return stdout.match(/http:\/\/127\.0\.0\.1:\d+/)?.[0];
  }, file);
  return { child, url };
}

async function stop(child) {
  if (child.exitCode !== null || child.signalCode !== null || !child.pid) return;
  const exited = once(child, "exit");
  child.kill();
  await exited;
}

function configuration(port, adapter) {
  return new Promise((resolveConfig, reject) => {
    const child = spawn(python, ["examples/mock_agents/configure.py", "--port", String(port), "--adapter", adapter],
      { env: { ...process.env, PYTHONUTF8: "1" } });
    let data = "";
    child.stdout.on("data", (chunk) => { data += chunk; });
    child.on("error", reject);
    child.on("exit", (code) => {
      if (code) reject(new Error("Could not generate Mock configuration"));
      else resolveConfig(JSON.parse(data));
    });
  });
}

async function connectBrowser() {
  const child = spawn(chrome, ["--headless=new", "--disable-gpu", "--no-first-run",
    "--disable-background-networking", "--remote-debugging-port=0", "--user-data-dir=" + profile,
    "--window-size=1320,950", "about:blank"], { stdio: "ignore" });
  children.push(child);
  let spawnError;
  child.on("error", (error) => { spawnError = error; });
  const portFile = join(profile, "DevToolsActivePort");
  const port = await waitFor(async () => {
    if (spawnError) throw spawnError;
    if (existsSync(portFile)) return (await readFile(portFile, "utf8")).split(/\r?\n/)[0];
  }, "Chrome DevTools");
  const tabs = await fetch("http://127.0.0.1:" + port + "/json/list").then((res) => res.json());
  socket = new WebSocket(tabs.find((tab) => tab.type === "page").webSocketDebuggerUrl);
  await new Promise((ready, reject) => {
    socket.addEventListener("open", ready, { once: true });
    socket.addEventListener("error", reject, { once: true });
  });
}

let serial = 0;
const browserErrors = [];
function call(method, params = {}) {
  const id = ++serial;
  return new Promise((resolveCall, reject) => {
    const timer = setTimeout(() => {
      socket.removeEventListener("message", receive);
      reject(new Error("Chrome timed out: " + method));
    }, 15000);
    function receive({ data }) {
      const message = JSON.parse(data);
      if (message.id !== id) return;
      clearTimeout(timer);
      socket.removeEventListener("message", receive);
      if (message.error) reject(new Error(JSON.stringify(message.error)));
      else resolveCall(message.result);
    }
    socket.addEventListener("message", receive);
    socket.send(JSON.stringify({ id, method, params }));
  });
}

async function evaluate(expression) {
  const response = await call("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
  if (response.exceptionDetails) throw new Error(response.exceptionDetails.exception?.description || response.exceptionDetails.text);
  return response.result.value;
}

const selector = (value) => "document.querySelector(" + JSON.stringify(value) + ")";
const visible = (value) => evaluate("Boolean(" + selector(value) + "?.getClientRects().length)");
const valueOf = (value) => evaluate(selector(value) + "?.value");
const readText = (value) => evaluate(selector(value) + "?.textContent");

async function click(value) {
  await waitFor(() => evaluate("Boolean(" + selector(value) + "?.getClientRects().length && !" + selector(value) + ".disabled)"),
    value);
  await evaluate(selector(value) + ".click()");
}

async function change(value, next) {
  await waitFor(() => visible(value), value);
  await evaluate("(() => {const el=" + selector(value) + ";el.value=" + JSON.stringify(next) +
    ";el.dispatchEvent(new Event('input',{bubbles:true}));el.dispatchEvent(new Event('change',{bubbles:true}));return true})()");
}

async function show(url) {
  await call("Page.navigate", { url });
  await waitFor(async () => (await readText("#connection")) === "本地服务已连接", "workbench connection");
}

async function register(config) {
  await click('[data-action="create-agent"]');
  await change("#agent-json", JSON.stringify(config));
  await click("#agent-save");
  await waitFor(() => evaluate("!document.querySelector('#agent-dialog').open && !document.querySelector('#notice').hidden"),
    "registered Agent");
}

async function startFromWorkbench(id, version, repeat, shouldSeeProgress) {
  await click("#run-active");
  await change("#run-mode", "external_http");
  await waitFor(() => visible("#run-agent"), "Agent inputs");
  await change("#run-agent", id);
  await waitFor(() => evaluate("Boolean(document.querySelector('#run-agent-version option'))"), "Agent config versions");
  await change("#run-agent-version", version);
  await change("#run-suite-id", "shopping-project10");
  await change("#run-suite-version", "1");
  await change("#run-repeat", repeat);
  assert.equal(await evaluate("document.querySelector('#run-judge').checked"), false);
  await click("#run-submit");
  if (shouldSeeProgress) {
    await waitFor(() => visible("#run-progress"), "external run progress");
    const progress = await readText("#run-progress");
    assert.match(progress, /Mock Shopping \(async\).*6 道用例.*12 次执行/);
  }
  await waitFor(() => visible("#report-link"), "generated report");
  const metadata = await readText("#results-meta");
  assert.match(metadata, /Mock Shopping/);
  assert.match(metadata, new RegExp("v" + version));
  const url = await evaluate("document.querySelector('#report-json').href");
  const report = await fetch(url).then((res) => res.json());
  assert.equal(report.summary.total_cases, 6);
  assert.equal(report.summary.total_attempts, repeat * 6);
  assert.equal(report.summary.cases.pass, 6);
  assert.equal(report.summary.execution.failed, 0);
  assert.equal(report.summary.judge.calls, 0);
  assert.equal(report.agent.agent_id, id);
  assert.equal(report.agent.config_version, version);
  assert.ok(report.cases.find((entry) => entry.case_id === "shopping_001").business_state.cart.P102 === 1);
  await click("#agent-evidence summary");
  assert.match(await readText("#agent-evidence-rows"), /证据/);
  await click('[data-action="case"][data-id="shopping_001"]');
  await waitFor(() => visible("#evidence-panel"), "seven-dimension case view");
  assert.match(await readText("#evidence-content"), /HTTP 200/);
  await click('[aria-controls="dimension-detail-evidence"]');
  assert.match(await readText("#dimension-detail-evidence"), /购物|cart|证据/);
  const attempts = report.cases.filter((entry) => entry.case_id === "shopping_001");
  await click(".trajectory-event > summary");
  await waitFor(() => visible(".trajectory-field"), "tool trace payload");
  assert.match(await readText(".trajectory-event-body"), /调用参数.*product_id.*返回结果/s);
  await click('[data-trace-view="json"]');
  assert.deepEqual(JSON.parse(await readText("#trajectory-json")), attempts[0].trace);
  if (repeat > 1) {
    await change("#trajectory-attempt", "1");
    assert.deepEqual(JSON.parse(await readText("#trajectory-json")), attempts[1].trace);
  }
  await click('[data-trace-view="cards"]');
  assert.equal(await visible("#trajectory-cards"), true);
  const htmlLink = await evaluate("document.querySelector('#report-link').href");
  const html = await fetch(htmlLink).then((res) => res.text());
  assert.match(html, /七维结果/);
  assert.match(html, /business_state/);
  const name = id.endsWith("async") ? "shopping-async" : "shopping-sync";
  await writeFile(join(output, name + ".json"), JSON.stringify(report, null, 2) + "\n");
  await writeFile(join(output, name + ".html"), html);
  return report.run_id;
}

async function verifyTrajectoryStates(url) {
  async function post(path, data) {
    const response = await fetch(url + "/api/v1" + path, {
      method: "POST", headers: { "Content-Type": "application/json", "Idempotency-Key": randomUUID() },
      body: JSON.stringify(data),
    });
    const body = await response.json();
    assert.ok(response.ok, JSON.stringify(body));
    return body;
  }

  const suite = { suite_id: "trajectory-demo", version: "1", name: "轨迹视图验证", cases: [
    { case_id: "steps", title: "核对工具调用", description: "核对指定商品库存与接口输出。", input: "查看可用库存", checks: [
      { check_id: "output", dimension: "result", type: "equals", source: "output", expected: "已确认", required: true },
      { check_id: "tool", dimension: "process", type: "equals", source: "trace[1].data.tool", expected: "inventory", required: true },
    ], explainability: {version:"1",scenario_goal:"验证库存工具与回复。",checks:{
      output:{name:"答复状态正确",purpose:"判断用户是否取得确认回复 <b>文本</b>"},
      tool:{name:"库存工具正确",purpose:"核对实际调用的工具"}
    }} },
  ] };
  const trace = [
    { id: "plan", seq: 0, type: "message", stage: "规划", data: { role: "assistant", content: "先获取库存" } },
    { id: "call", seq: 2, type: "tool_call", data: { stage: "查询", tool: "inventory", args: { code: "P102" }, result: { remaining: 4 } } },
    { id: "answer", seq: 3, type: "message", data: { stage: "查询", role: "assistant", content: "剩余 <b>4</b> 件" } },
    { id: "review", seq: 7, type: "message", data: { stage: "规划", role: "assistant", content: "结束" } },
  ];
  await post("/suites", suite);
  const { run_id: runId } = await post("/runs", {
    suite_id: suite.suite_id, suite_version: "1", mode: "fixture", judge_profile: "off", repeat_count: 3,
    fixtures: [
      { case_id: "steps", repeat_index: 0, output: "已确认", trace },
      { case_id: "steps", repeat_index: 1, output: "未确认", trace: [] },
      { case_id: "steps", repeat_index: 2, output: "已确认" },
    ],
  });
  await waitFor(async () => (await fetch(url + "/api/v1/runs/" + runId).then((result) => result.json())).status === "completed",
    "trajectory fixture run");
  await show(url + "/?trajectory-check#history");
  await change("#history-suite", suite.suite_id);
  await click('[data-action="run-detail"][data-id="' + runId + '"]');
  await waitFor(() => visible(".trajectory-group"), "trajectory groups");
  assert.match(await readText(".case-context"), /核对指定商品库存与接口输出/);
  await click('[aria-controls="dimension-detail-result"]');
  const outputCheck = '.explain-check[data-check-id="output"]';
  assert.match(await readText(outputCheck), /答复状态正确.*评测目的.*判断用户是否取得确认回复.*预期值.*已确认.*实际值.*已确认/s);
  assert.equal(await evaluate(`document.querySelector(${JSON.stringify(outputCheck)}).querySelector('.check-purpose span b') === null`), true);
  const canonicalCheck = await readText(outputCheck);
  await click('[data-check-mode="list"]');
  assert.equal(await readText(outputCheck), canonicalCheck);
  await change("#trajectory-attempt", "1");
  assert.match(await readText(outputCheck), /失败.*预期值.*已确认.*实际值.*未确认/s);
  await change("#check-filter", "fail");
  assert.equal(await visible(outputCheck), true);
  await change("#trajectory-attempt", "0");
  assert.equal(await visible(outputCheck), false);
  await change("#check-filter", "all");
  await click('[data-check-mode="cards"]');
  await click('[aria-controls="dimension-detail-process"]');
  await click('#dimension-detail-process .evidence-ref summary');
  await click('#dimension-detail-process [data-explanation-action="jump-trace"]');
  assert.equal(await evaluate('document.querySelector(\'.trajectory-event[data-trace-id="call"]\').open'), true);
  await click('[data-explanation-action="back-check"]');
  assert.equal(await visible('#dimension-detail-process [data-check-id="tool"]'), true);
  // Jump rebuilt the event tree; restore the fully collapsed baseline for trajectory assertions.
  assert.deepEqual(await evaluate("Array.from(document.querySelectorAll('.trajectory-group-toggle'), button => button.textContent.trim().replace(/\\s+/g, ' '))"),
    ["› 规划 1 条", "› 查询 2 条", "› 规划 1 条"]);
  assert.deepEqual(await evaluate("Array.from(document.querySelectorAll('.trajectory-sequence'), part => part.textContent)"),
    ["#0", "#2", "#3", "#7"]);
  const group = "#trajectory-group-1";
  const groupToggle = '[data-trace-action="group"][aria-controls="trajectory-group-1"]';
  const expand = '[data-trace-action="expand"][aria-controls="trajectory-group-1"]';
  await click(expand);
  await waitFor(async () => (await readText(group)).includes("剩余 <b>4</b> 件"), "expanded trace content");
  assert.equal(await evaluate("document.querySelectorAll('#trajectory-group-1 details[open]').length"), 2);
  assert.equal(await evaluate("document.querySelectorAll('#trajectory-group-1 pre b').length"), 0);
  await click(expand);
  assert.equal(await evaluate("document.querySelectorAll('#trajectory-group-1 details[open]').length"), 0);
  await click(groupToggle);
  assert.equal(await visible(group), false);
  await click(groupToggle);
  assert.equal(await visible(group), true);
  await click('[data-trace-view="json"]');
  assert.deepEqual(JSON.parse(await readText("#trajectory-json")), trace);
  await change("#trajectory-attempt", "1");
  assert.deepEqual(JSON.parse(await readText("#trajectory-json")), []);
  await click('[data-trace-view="cards"]');
  assert.match(await readText("#trajectory-empty"), /已采集轨迹，共 0 条事件/);
  await change("#trajectory-attempt", "2");
  assert.match(await readText("#trajectory-empty"), /未采集轨迹/);
  await click('[data-trace-view="json"]');
  assert.equal(await visible("#trajectory-json"), false);
  await change("#trajectory-attempt", "0");
  assert.deepEqual(JSON.parse(await readText("#trajectory-json")), trace);
  for (const width of [1440, 1280, 390]) {
    await call("Emulation.setDeviceMetricsOverride", {width,height:900,deviceScaleFactor:1,mobile:false});
    await click('[data-trace-view="cards"]');
    const bounds = await evaluate(`({viewport:document.documentElement.clientWidth, body:document.documentElement.scrollWidth})`);
    assert.ok(bounds.body <= bounds.viewport, JSON.stringify(bounds));
    await evaluate(`document.querySelector('.case-context').scrollIntoView({block:'start'})`);
    const screenshot = await call("Page.captureScreenshot", {format:"png"});
    await writeFile(join(output, `explainability-${width}.png`), Buffer.from(screenshot.data,"base64"));
  }
  await call("Emulation.setDeviceMetricsOverride", { width: 390, height: 900, deviceScaleFactor: 1, mobile: false });
  await click('[data-trace-view="cards"]');
  const mobileWidth = await evaluate(`(() => {
    const panel = document.getElementById("trajectory");
    return { viewport: document.documentElement.clientWidth, right: panel.getBoundingClientRect().right,
      content: panel.scrollWidth, panel: panel.clientWidth };
  })()`);
  assert.ok(mobileWidth.right <= mobileWidth.viewport && mobileWidth.content <= mobileWidth.panel,
    JSON.stringify(mobileWidth));
  await call("Emulation.clearDeviceMetricsOverride");
  await click("#rescore-open");
  const changedChecks = suite.cases[0].checks.map(check=>check.check_id === "output" ? {...check,expected:"未确认"} : check);
  await change("#run-scoring", JSON.stringify({steps:{checks:changedChecks}}));
  await click("#run-submit");
  await waitFor(async()=> (await evaluate("document.querySelector('#report-link').href")).includes("/report") && !(await evaluate("document.querySelector('#report-link').href")).includes(runId), "rescored report");
  const rescoreUrl = await evaluate("document.querySelector('#report-json').href");
  const rescored = await fetch(rescoreUrl).then(res=>res.json());
  assert.equal(rescored.source_run_id,runId);
  await waitFor(()=>visible("#compare-submit"),"comparison controls");
  await change("#compare-baseline",runId);
  await change("#compare-candidate",rescored.run_id);
  await click("#compare-submit");
  await waitFor(()=>visible(".comparison-explanation"),"comparison with explanation");
  await click(".comparison-explanation summary");
  const compareText = await readText(".comparison-explanation");
  assert.match(compareText,/基线.*答复状态正确.*预期.*已确认.*候选.*预期.*未确认/s);
  const firstCheck = await fetch(url+"/api/v1/runs/"+runId+"/cases/steps/explanation?repeat_index=0").then(res=>res.json());
  assert.equal(firstCheck.attempts[0].checks[0].target.value,"已确认");

  const version = await post("/evaluator-center/versions", {
    evaluator_id: "trajectory-review", title: "轨迹确认评测器",
    rubrics: [{ category: "must_pass", check: changedChecks[0] }],
  });
  await post("/evaluator-center/versions/" + version.version_id + "/publish", {});
  await post("/evaluator-center/versions", {
    evaluator_id: "trajectory-review", title: "草稿评测器",
    rubrics: [{ category: "must_pass", check: changedChecks[0] }],
  });
  await click("#rescore-open");
  await waitFor(async () => (await readText("#run-evaluator-version")).includes("轨迹确认评测器"), "published evaluator in rescore");
  assert.doesNotMatch(await readText("#run-evaluator-version"), /草稿评测器/);
  await change("#run-scoring", "{}");
  await change("#run-evaluator-version", version.version_id);
  assert.equal(await visible("#run-scoring"), false);
  await click("#run-submit");
  await waitFor(() => evaluate(`state.run?.evaluator_version_id === "${version.version_id}" && !state.busy`), "report with selected evaluator");
  const rescoredStatus = await evaluate("state.run");
  assert.equal(rescoredStatus.record_source_run_id, runId);
  assert.equal(rescoredStatus.source_run_id, rescored.run_id);
  assert.equal(await evaluate("state.report.summary.judge.calls"), 0);

  const bulkTrace = Array.from({length:500},(_,i)=>({id:`step-${i}`,seq:i,type:"message",data:{role:"assistant",content:`Step ${i}`}}));
  const large = await post("/runs",{suite_id:suite.suite_id,suite_version:"1",mode:"fixture",judge_profile:"off",repeat_count:10,
    fixtures:[{case_id:"steps",output:"已确认",trace:bulkTrace}]});
  await waitFor(async()=> (await fetch(url+"/api/v1/runs/"+large.run_id).then(res=>res.json())).status === "completed", "ten repeat / 500 event fixture");
  await show(url+"/?large-explanation#history");
  await change("#history-suite", suite.suite_id);
  await click(`[data-action="run-detail"][data-id="${large.run_id}"]`);
  await waitFor(()=>visible(".trajectory-event"),"large trace");
  assert.equal(await evaluate("document.querySelectorAll('.trajectory-event').length"),500);
  assert.equal(await evaluate("document.querySelectorAll('.trajectory-event-body pre').length"),0);
  await change("#trajectory-attempt","9");
  assert.equal(await valueOf("#trajectory-attempt"),"9");
  await call("Emulation.setDeviceMetricsOverride",{width:390,height:900,deviceScaleFactor:1,mobile:false});
  const largeBounds = await evaluate("({viewport:document.documentElement.clientWidth,body:document.documentElement.scrollWidth})");
  assert.ok(largeBounds.body <= largeBounds.viewport,JSON.stringify(largeBounds));
  await call("Emulation.clearDeviceMetricsOverride");
}

async function verifyRunningCancellation(url, config) {
  let agentCalls = 0;
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const agent = createServer(async (request, response) => {
    request.resume();
    agentCalls++;
    await gate;
    response.setHeader("Content-Type", "application/json");
    response.end(JSON.stringify({ ok: true, payload: { value: { message: "Mock reply" } } }));
  });
  await new Promise(resolve => agent.listen(0, "127.0.0.1", resolve));
  try {
    const post = async (path, payload) => {
      const response = await fetch(url + "/api/v1" + path, {
        method: "POST", headers: { "Content-Type": "application/json", "Idempotency-Key": randomUUID() },
        body: JSON.stringify(payload),
      });
      const result = await response.json();
      assert.ok(response.ok, JSON.stringify(result));
      return result;
    };
    const agentId = "mock-cancellation";
    await post("/agents", { ...config, agent_id: agentId, name: "Cancellation Mock",
      timeout: { ...config.timeout, request_timeout_ms: 8000, execution_timeout_ms: 12000 },
      base_url: "http://127.0.0.1:" + agent.address().port });
    const payload = {
      suite_id: "shopping-project10", suite_version: "1", agent_id: agentId, agent_config_version: "1",
      judge_profile: "off", mode: "external_http", repeat_count: 1,
    };
    const { run_id: runId } = await post("/runs", payload);
    await waitFor(() => agentCalls === 1, "first cancellation Mock call");
    const { run_id: waitingId } = await post("/runs", payload);
    const runState = async (id) => fetch(url + "/api/v1/runs/" + id).then(res => res.json());
    await waitFor(async () => (await runState(waitingId)).status === "running", "Run waiting for execution Worker");
    await show(url + "/#workbench?run_id=" + waitingId);
    await click("#run-cancel");
    await waitFor(async () => (await readText("#run-progress")).includes("取消请求已受理"),
      "acknowledged cancellation before Trial started");

    await show(url + "/#workbench?run_id=" + runId);
    await waitFor(() => visible("#run-cancel"), "running cancellation button");
    assert.equal((await readText("#run-cancel")).trim(), "取消运行");
    await click("#run-cancel");
    await waitFor(async () => (await readText("#run-progress")).includes("等待当前轮次结束后取消"),
      "acknowledged cancellation");
    assert.equal(await evaluate("document.querySelector('#run-cancel').disabled"), true);
    release();
    await waitFor(async () => (await readText("#results-note")).includes("这次运行已取消"), "cancelled Run");
    assert.equal(await visible("#run-cancel"), false);
    assert.equal(await visible("#report-link"), false);
    assert.equal(agentCalls, 1);
    await waitFor(async () => (await runState(waitingId)).status === "cancelled", "waiting Run cancelled");
    assert.equal((await runState(waitingId)).finished_cases, 0);
    assert.equal(await evaluate('document.querySelectorAll(\'#case-rows [data-action="case"]\').length'), 1);
    await click('#case-rows [data-action="case"]');
    await waitFor(() => visible("#evidence-panel"), "preserved evidence from the completed Trial");
    await show(url + "/#workbench?run_id=" + runId);
    await click('#case-rows [data-action="case"]');
    await waitFor(() => visible("#evidence-panel"), "reopened evidence for a cancelled Run");
    return runId;
  } finally {
    release();
    agent.close();
  }
}

const modelRequests = [];
const localModel = createServer(async (request, response) => {
  request.setEncoding("utf8");
  let raw = "";
  for await (const part of request) raw += part;
  const payload = JSON.parse(raw);
  const task = JSON.parse(payload.messages[1].content);
  modelRequests.push(task["数量"]);
  const cases = Array.from({ length: task["数量"] }, (_, i) => ({
    title: "Mock 候选 " + (i + 1), input: "确认库存", expected_outcome: "返回库存",
    checks: [{ check_id: "has-output", dimension: "result", type: "exists", source: "output", required: true }],
  }));
  response.writeHead(200, { "Content-Type": "application/json" });
  response.end(JSON.stringify({ choices: [{ message: { content: JSON.stringify({ cases }) } }] }));
});

async function verifyCaseCenter(url, syncAgent) {
  const center = '[data-view="catalog"]';
  const command = (kind, id) => `[data-center="${kind}"]${id ? `[data-id="${id}"]` : ""}`;
  const switchTab = (tab) => click(`[data-center-tab="${tab}"]`);
  const clickCommand = (kind, id) => click(command(kind, id));
  const submit = () => click('#center-dialog [type="submit"]');
  const close = () => click('#center-dialog .close-dialog');
  const title = (search) => waitFor(async () => (await readText("#center-title")).includes(search), search);
  const snapshot = async (name) => {
    const { data } = await call("Page.captureScreenshot", { format: "png" });
    await writeFile(join(output, name + ".png"), Buffer.from(data, "base64"));
  };
  await click(center);
  await switchTab("cases");
  await clickCommand("create-case");
  await change("#cc-case-id", "cc-browser");
  await change("#cc-case-title", "浏览器创建 Case");
  await change("#cc-case-format", "json");
  const shopping = JSON.parse(await readFile("examples/mock_agents/shopping-suite.json", "utf8")).cases[0];
  await change("#cc-case-input", JSON.stringify(shopping.input));
  await submit();
  await title("浏览器创建 Case");
  await close();
  await clickCommand("import-case");
  await change("#cc-json-input", JSON.stringify({ ...shopping, case_id: "cc-imported" }));
  await submit();
  await title("确认导入 Case");
  assert.equal((await fetch(url + "/api/v1/cases/cc-imported")).status, 404);
  await submit();
  await waitFor(() => evaluate("!document.querySelector('#center-dialog').open"), "confirmed Case import");

  await clickCommand("generate");
  await change("#cc-ai-task", "确认库存，返回可核对的结果");
  await change("#cc-ai-count", "2");
  await submit();
  await title("编辑并确认生成结果");
  await clickCommand("regenerate", "1");
  await waitFor(() => modelRequests.length === 2, "one regenerated draft");
  await waitFor(() => evaluate("!state.busy"), "generation result");
  const first = JSON.parse(await valueOf("#cc-generated-0"));
  first.title = "人工核对后的 AI Case";
  await change("#cc-generated-0", JSON.stringify(first));
  await submit();
  await waitFor(() => evaluate("!document.querySelector('#center-dialog').open"), "confirmed AI import");
  assert.deepEqual(modelRequests, [2, 1]);
  assert.match(await readText("#center-case-table"), /人工核对后的 AI Case/);

  await switchTab("suites");
  await clickCommand("create-suite");
  await change("#cc-suite-id", "cc-browser-suite");
  await change("#cc-suite-title", "浏览器购物回归集");
  await change("#cc-suite-scenario", "购物回归");
  await change("#cc-suite-kind", "bad");
  await change("#cc-suite-tags", "购物,浏览器");
  await submit();
  await title("浏览器购物回归集");
  await change("#cc-member-case", "cc-browser");
  await clickCommand("member-add");
  await waitFor(async () => (await readText("#center-dialog-body")).includes("浏览器创建 Case"), "pinned Case");
  await clickCommand("suite-publish", "cc-browser-suite@1");
  await title("发布并冻结评测集");
  await submit();
  await waitFor(() => visible(command("run", "cc-browser-suite@1")), "published action");
  await clickCommand("suite-derive", "cc-browser-suite@1");
  await submit();
  await title("浏览器购物回归集 · v2");
  await change("#cc-member-case", "cc-imported");
  await clickCommand("member-add");
  await waitFor(() => evaluate("!state.busy"), "added draft member");
  await clickCommand("suite-diff", "cc-browser-suite@2");
  await title("版本差异");
  assert.match(await readText("#center-dialog-body"), /新增 1/);
  await close();
  await change("#center-tag-filter", "浏览器");
  assert.match(await readText("#center-suite-table"), /已发布/);
  assert.doesNotMatch(await readText("#center-suite-table"), /shopping-project10/);
  await snapshot("case-center-suites-desktop");
  await call("Emulation.setDeviceMetricsOverride", { width: 390, height: 870, deviceScaleFactor: 1, mobile: false });
  assert.ok(await evaluate("document.body.scrollWidth <= window.innerWidth"));
  await snapshot("case-center-suites-mobile");
  await call("Emulation.clearDeviceMetricsOverride");
  await change("#center-tag-filter", "");
  await clickCommand("run", "cc-browser-suite@1");
  assert.equal(await valueOf("#run-suite-id"), "cc-browser-suite");
  assert.deepEqual(await evaluate("Array.from(document.querySelector('#run-suite-version').options, option => option.value)"), ["1"]);
  await change("#run-agent", syncAgent);
  await waitFor(() => evaluate("!state.busy && document.querySelector('#run-agent-version').options.length > 0"), "Agent configuration");
  await click("#run-submit");
  await waitFor(() => evaluate("state.report?.suite_id === 'cc-browser-suite'"), "new published suite report");
  const report = await evaluate("state.report");
  assert.equal(report.cases[0].case_status, "pass");
  assert.equal(report.summary.judge.calls, 0);
  await click('[data-action="case"][data-id="cc-browser"]');
  await waitFor(() => evaluate("!state.busy && state.detail?.case_id === 'cc-browser'"), "open published Case evidence");
  await clickCommand("mine-current");
  await submit();
  await title("浏览器创建 Case");
  assert.match(await readText("#center-dialog-body"), /Trial/);
  const traceHref = await evaluate("document.querySelector('#center-dialog [data-candidate-trace]')?.href");
  assert.ok(traceHref?.includes("snapshot_id=" + report.cases[0].trace_snapshot_id));
  await change("#cc-case-kind", "bad");
  await change("#cc-review-suite", "cc-browser-suite@2");
  await submit();
  await waitFor(async () => (await readText("#center-dialog-body")).includes("已通过"), "candidate approval");
  await close();
  await switchTab("suites");
  await clickCommand("suite-detail", "cc-browser-suite@2");
  await title("浏览器购物回归集 · v2");
  assert.match(await readText("#center-dialog-body"), /mined-/);
  await call("Page.setDownloadBehavior", { behavior: "allow", downloadPath: output });
  await clickCommand("suite-export", "cc-browser-suite@2");
  const download = join(output, "cc-browser-suite@2.json");
  await waitFor(() => existsSync(download), "exported Suite JSON");
  assert.equal(JSON.parse(await readFile(download, "utf8")).cases.length, 3);
  await close();
  return report.run_id;
}

async function verifyRealTrace(workbench, demoPort) {
  const traceAgent = {
    agent_id: "trace-demo-sync", name: "Trace SDK Browser Demo", adapter_type: "sync_http",
    base_url: "http://127.0.0.1:" + demoPort, session_mode: "stateless",
    request: { path: "/sync", input_mapping: { message: "turn.input.message" } },
    response: { output_path: "$.output", evidence: { trace_path: "$.observation.trace" } },
  };
  const suite = {
    suite_id: "trace-browser", title: "Trace Browser", cases: [{
      case_id: "shopping-trace", title: "购物检索", input: { message: "查询" },
      checks: [{ check_id: "node-rubric", dimension: "retrieval", type: "equals",
        required: true, source: "trace_spans[0].name", expected: "没有记录的名称" }],
    }],
  };
  await click('[data-view="agents"]');
  await register(traceAgent);
  const verify = '[data-action="verify-sdk"][data-id="' + traceAgent.agent_id + '"]';
  await click(verify);
  await waitFor(async () => (await readText("#sdk-result")).includes("尚未收到"), "SDK waiting state");
  assert.equal(await visible("#sdk-trace-link"), false);
  assert.match(await valueOf("#sdk-guide"), /agent_id="trace-demo-sync"/);
  assert.ok((await valueOf("#sdk-guide")).includes(workbench + "/api/v1/traces"));
  await call("Page.bringToFront");
  await call("Browser.grantPermissions", { origin: workbench, permissions: ["clipboardReadWrite", "clipboardSanitizedWrite"] });
  await call("Runtime.evaluate", { expression: 'document.querySelector("#sdk-copy-guide").click()', userGesture: true });
  await waitFor(() => readText("#sdk-copy-status"), "AI guide copy result");
  assert.equal(await readText("#sdk-copy-status"), "已复制。");
  assert.equal((await evaluate("navigator.clipboard.readText()")).replaceAll("\r\n", "\n"), await valueOf("#sdk-guide"));
  await click('#sdk-dialog [data-close="sdk-dialog"]');
  await call("Runtime.evaluate", { expression: 'document.querySelector("#sdk-copy-install").click()', userGesture: true });
  await waitFor(() => readText("#sdk-install-status"), "install command copy result");
  assert.equal(await readText("#sdk-install-status"), "已复制。");
  assert.equal(await evaluate("navigator.clipboard.readText()"), await readText("#sdk-install"));
  await call("Emulation.setDeviceMetricsOverride", { width: 390, height: 860, deviceScaleFactor: 1, mobile: false });
  assert.ok(await evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"));
  assert.equal(await evaluate('getComputedStyle(document.querySelector("#view-agents .interface-gap")).borderInlineStartColor'), "rgb(169, 52, 57)");
  await call("Emulation.clearDeviceMetricsOverride");
  const suitePath = join(output, "trace-suite.json");
  await writeFile(suitePath, JSON.stringify(suite));
  await click('[data-view="workbench"]');
  await click("#import-open");
  await selectFile("#import-file", suitePath);
  await waitFor(async () => (await readText("#import-preview")).includes("说明完整性提示"), "Trace suite preview");
  await click("#import-submit");
  await waitFor(() => evaluate("!document.querySelector('#import-dialog').open"), "Trace suite saved");
  await click("#run-active");
  await change("#run-mode", "external_http");
  await change("#run-agent", traceAgent.agent_id);
  await waitFor(() => evaluate("document.querySelector('#run-agent-version').value === '1'"), "Trace Agent version");
  await change("#run-suite-id", suite.suite_id);
  await change("#run-suite-version", "1");
  await change("#run-repeat", 2);
  await click("#run-submit");
  await waitFor(() => evaluate("state.report?.suite_id === 'trace-browser' && !state.busy"), "SDK evaluation report");
  const report = await fetch(await evaluate("document.querySelector('#report-json').href")).then(res => res.json());
  assert.equal(report.agent.agent_id, traceAgent.agent_id);
  assert.equal(report.summary.judge.calls, 0);
  const row = report.cases[0];
  const ref = row.trace_refs[0];
  assert.equal(row.trace_collection_status, "complete");
  assert.equal(row.trace_spans.length, 4);
  await click('[data-view="agents"]');
  await click(verify);
  await waitFor(() => visible("#sdk-trace-link"), "SDK receipt displayed");
  await click("#sdk-refresh");
  await waitFor(() => visible("#sdk-trace-link"), "SDK receipt refreshed");
  assert.match(await readText("#sdk-result"), /4 个 Span · 采集完整/);
  await click("#sdk-trace-link");
  await waitFor(() => visible("#trace-detail"), "verified SDK Trace detail");
  assert.equal(await evaluate("new URLSearchParams(location.hash.split('?')[1]).get('agent_id')"), traceAgent.agent_id);
  await click('[data-view="workbench"]');
  await click('[data-action="case"][data-id="shopping-trace"]');
  await click('[aria-controls="dimension-detail-retrieval"]');
  await click('[data-check-id="node-rubric"] .evidence-ref summary');
  await click('[data-check-id="node-rubric"] .evidence-span');
  await waitFor(() => evaluate("Boolean(document.querySelector('#trace-span-content .trace-field'))"), "Rubric Span field");
  const url = await evaluate("location.href");
  assert.match(url, /snapshot_id=/);
  assert.match(url, /span_id=/);
  assert.ok((await readText("#trace-span-content")).includes(row.trace_spans[0].name));
  const original = await evaluate("document.querySelector('#trace-selected-name').textContent");
  await call("Page.reload");
  await waitFor(async () => (await readText("#trace-selected-name")) === original, "refreshed Span location");
  const firstSpan = await evaluate("projection.spans[0]");
  const badSpanLink = new URLSearchParams(new URL(url).hash.split("?")[1]);
  badSpanLink.set("span_id", firstSpan.span_id);
  badSpanLink.set("source", firstSpan.source === "sdk" ? "import" : "sdk");
  await evaluate("location.hash = " + JSON.stringify("#trace?" + badSpanLink));
  await waitFor(() => visible("#trace-error"), "wrong Span source is shown as missing");
  assert.equal(await evaluate("projection.span"), null);
  assert.equal(await evaluate("document.querySelector('[data-trace-span][aria-pressed=true]') !== null"), false);
  await evaluate("location.hash = " + JSON.stringify(new URL(url).hash));
  await waitFor(async () => (await readText("#trace-selected-name")) === original, "restore the valid Span link");
  await click('[data-trace-view-mode="timeline"]');
  assert.equal(await evaluate("document.querySelectorAll('.trace-waterfall').length"), 4);
  const bars = await evaluate("Object.fromEntries([...document.querySelectorAll('.trace-waterfall i')].map(el=>[el.closest('button').querySelector('strong').textContent,[parseFloat(el.style.getPropertyValue('--left')),parseFloat(el.style.getPropertyValue('--width'))]]))");
  const [search, inventory, format] = ["查找商品目录", "检查库存", "整理回复"].map(name => bars[name]);
  assert.ok(search[0] < inventory[0] + inventory[1] && inventory[0] < search[0] + search[1]);
  assert.ok(format[0] >= Math.max(search[0]+search[1],inventory[0]+inventory[1])-0.001);
  assert.match(await readText("#trace-span-rows"), /历史事件/);
  await click('[data-trace-view-mode="tree"]');
  const parent = await evaluate("document.querySelector('[data-trace-toggle]').dataset.traceToggle");
  await click('[data-trace-toggle="' + parent + '"]');
  assert.equal(await evaluate("document.querySelectorAll('[data-trace-span]').length"), 2);
  await click('[data-trace-toggle="' + parent + '"]');
  await click('[data-span-tab="json"]');
  assert.match(await readText("#trace-span-content"), /"span_id"/);
  await call("Emulation.setDeviceMetricsOverride", { width:390, height:850, deviceScaleFactor:1, mobile:false });
  const mobile = await evaluate("({ viewport:document.documentElement.clientWidth, width:document.documentElement.scrollWidth })");
  assert.ok(mobile.width <= mobile.viewport, JSON.stringify(mobile));
  await call("Emulation.clearDeviceMetricsOverride");
  const detailImage = await call("Page.captureScreenshot", { format:"png", captureBeyondViewport:false });
  await writeFile(join(output, "trace-detail.png"), Buffer.from(detailImage.data, "base64"));

  await click('#trace-detail-header a[href*="trial_id"]');
  await waitFor(() => evaluate("!state.busy && selectedAttempt()?.trial_id === " + JSON.stringify(row.trial_id)), "return to exact Trial");
  const second = report.cases.find(attempt => attempt.repeat_index === 1);
  assert.ok(second);
  const secondLink = "#workbench?" + new URLSearchParams({ run_id:report.run_id, case_id:second.case_id, trial_id:second.trial_id });
  await evaluate("location.hash = " + JSON.stringify(secondLink));
  await waitFor(() => evaluate("!state.busy && selectedAttempt()?.trial_id === " + JSON.stringify(second.trial_id)), "select non-default Trial in the same Run");
  await call("Page.reload");
  await waitFor(() => evaluate("typeof state !== 'undefined' && !state.busy && selectedAttempt()?.trial_id === " + JSON.stringify(second.trial_id)), "reload shared Trial link");
  await click('[data-view="trace"]');
  await change('#trace-filters [name="agent_id"]', traceAgent.agent_id);
  await change('#trace-filters [name="source"]', "sdk");
  await click('#trace-filters [type="submit"]');
  await waitFor(async () => (await readText("#trace-page-range")).endsWith("/ 2"), "combined Trace filters");
  assert.match(await readText("#trace-list-rows"), /SDK \/ HTTP/);
  const screen = await call("Page.captureScreenshot", { format:"png", captureBeyondViewport:false });
  await writeFile(join(output, "trace-list.png"), Buffer.from(screen.data, "base64"));

  const latest = workbench + "/api/v1/traces/" + traceAgent.agent_id + "/" + ref.trace_id;
  const exported = await fetch(latest + "/export").then(res => res.json());
  assert.equal(exported.spans.length, 5);
  assert.equal(exported.evidence.length >= 2, true);
  await call("Browser.setDownloadBehavior", { behavior:"allow", downloadPath:output });
  await click('#trace-list-rows a[download]');
  await waitFor(() => existsSync(join(output, "export.json")) || existsSync(join(output, "export")), "browser Trace export");
  const importPath = join(output, "trace-import.json");
  await writeFile(importPath, JSON.stringify(exported));
  await click('[data-trace-command="import"]');
  const invalidPath = join(output, "trace-invalid.json");
  await writeFile(invalidPath, '{"trace":[{"seq":"invalid"}]}');
  await selectFile("#trace-import-file", invalidPath);
  await click("#trace-import-check");
  await waitFor(async () => (await readText("#trace-import-error")).includes("trace[0]"), "import validation path");
  await selectFile("#trace-import-file", importPath);
  await click("#trace-import-check");
  await waitFor(() => visible("#trace-import-submit"), "import preview");
  assert.match(await readText("#trace-import-preview"), /可导入/);
  await click("#trace-import-submit");
  await waitFor(() => evaluate("!document.querySelector('#trace-import-dialog').open"), "Trace file imported");
  await click("#trace-clear");
  await change('#trace-filters [name="source"]', "import");
  await click('#trace-filters [type="submit"]');
  await waitFor(async () => (await readText("#trace-list-rows")).includes("imported"), "imported Trace list");
  assert.match(await readText("#trace-list-rows"), /导入/);
  for (const number of [1, 2]) {
    const response = await fetch("http://127.0.0.1:" + demoPort + "/sync", {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({message:"Online " + number}),
    });
    assert.equal(response.status, 200);
  }
  await click("#trace-clear");
  await click("#trace-next");
  await waitFor(async () => (await readText("#trace-page-range")).startsWith("21"), "Trace second page");
  return { run:report.run_id, ref, latest, url };
}

async function selectFile(selector, path) {
  const tree = await call("DOM.getDocument");
  const input = await call("DOM.querySelector", { nodeId:tree.root.nodeId, selector });
  await call("DOM.setFileInputFiles", { nodeId:input.nodeId, files:[path] });
}

try {
  await mkdir(output, { recursive: true });
  assert.ok(!existsSync(join(dataRoot, "runs")), "Pass a new verification output directory");
  const mock = await start("examples/mock_agents/shopping_agent_server.py", ["--port", "0"]);
  const port = new URL(mock.url).port;
  await new Promise(resolve => localModel.listen(0, "127.0.0.1", resolve));
  const traceEnv = {
    PROJECT_B_CASE_GENERATOR_BASE_URL: "http://127.0.0.1:" + localModel.address().port + "/v1",
    PROJECT_B_CASE_GENERATOR_API_KEY: "test-config-local-only",
    PROJECT_B_CASE_GENERATOR_MODEL: "case-center-local-mock",
    PROJECT_B_CASE_GENERATOR_API: "chat_completions",
    PROJECT_B_TRACE_KEY_REFS: JSON.stringify({"trace-demo-sync":"PROJECT_B_TRACE_DEMO_SYNC","trace-demo-async":"PROJECT_B_TRACE_DEMO_ASYNC"}),
    PROJECT_B_TRACE_DEMO_SYNC: randomUUID(),
    PROJECT_B_TRACE_DEMO_ASYNC: randomUUID(),
  };
  const workbench = await start("examples/seven_dimensions/server.py", ["--port", "0", "--project-b-data", dataRoot], traceEnv);
  const traceDemo = await start("examples/mock_agents/trace_agent_server.py", ["--collector", workbench.url], traceEnv);
  await connectBrowser();
  socket.addEventListener("message", ({ data }) => {
    const event = JSON.parse(data);
    if (event.method === "Runtime.exceptionThrown") {
      const error = event.params.exceptionDetails;
      browserErrors.push(error.exception?.description || error.text);
    }
  });
  await call("Runtime.enable");
  await show(workbench.url + "/#agents");
  const sync = await configuration(port, "sync_http");
  const asyncConfig = await configuration(port, "async_http");
  await register(sync);
  await register(asyncConfig);
  assert.match(await readText("#agent-rows"), /Mock Shopping \(sync\).*Mock Shopping \(async\)|Mock Shopping \(async\).*Mock Shopping \(sync\)/s);

  await show(workbench.url + "/?agent-link#agents?agent_id=" + encodeURIComponent(sync.agent_id));
  await waitFor(() => visible("#agent-version"), "linked Agent version editor after loading");
  assert.equal(JSON.parse(await valueOf("#agent-json")).agent_id, sync.agent_id);
  await click('#agent-dialog [data-close="agent-dialog"]');
  await click('[data-action="edit-agent"][data-id="' + sync.agent_id + '"]');
  assert.equal(await valueOf("#agent-version"), "1");
  await change("#agent-json", JSON.stringify({ ...sync, name: "Mock Shopping (sync) v2" }));
  await click("#agent-save");
  await waitFor(() => evaluate("!document.querySelector('#agent-dialog').open"), "version 2 saved");
  assert.match(await readText("#agent-rows"), /v2/);

  await click('[data-view="catalog"]');
  await click('[data-action="create-case"]');
  await change("#catalog-json",JSON.stringify({case_id:"metadata-editor",title:"说明编辑",input:"确认库存",checks:[{check_id:"has-answer",dimension:"result",type:"exists",source:"output",required:true}]}));
  await click("#catalog-preview-button");
  await waitFor(()=>visible("#catalog-scenario-goal"),"metadata editor");
  await change("#catalog-scenario-goal","检查库存答复");
  await change('[data-meta-field="name"]',"有库存答复");
  await change('[data-meta-field="purpose"]',"核对是否返回结果");
  await click("#catalog-apply-metadata");
  const edited = JSON.parse(await valueOf("#catalog-json"));
  assert.equal(edited.explainability.checks["has-answer"].purpose,"核对是否返回结果");
  await click("#catalog-save");
  await waitFor(()=>evaluate("!document.querySelector('#catalog-dialog').open"),"saved metadata");
  const stored = await fetch(workbench.url+"/api/v1/cases/metadata-editor").then(res=>res.json());
  assert.deepEqual(stored.definition.explainability,edited.explainability);
  await click('[data-view="workbench"]');
  await click("#run-active");
  await click("#run-import-suite");
  const tree = await call("DOM.getDocument");
  const input = await call("DOM.querySelector", { nodeId: tree.root.nodeId, selector: "#import-file" });
  await call("DOM.setFileInputFiles", { nodeId: input.nodeId, files: [resolve("examples/mock_agents/shopping-suite.json")] });
  await waitFor(async () => (await readText("#import-preview")).includes("说明完整性提示"), "validated case preview");
  await click("#import-submit");
  await waitFor(() => evaluate("!document.querySelector('#import-dialog').open"), "shopping suite");
  await waitFor(() => evaluate("document.querySelector('#run-dialog').open"), "return to start form");
  assert.match(await readText("#run-suite-preview"), /6 道启用 Case/);
  await click('[data-close="run-dialog"]');
  const syncRun = await startFromWorkbench(sync.agent_id, "1", 1, false);
  const asyncRun = await startFromWorkbench(asyncConfig.agent_id, "1", 2, true);
  const cancelledRun = await verifyRunningCancellation(workbench.url, sync);
  const centerRun = await verifyCaseCenter(workbench.url, sync.agent_id);
  const artifact = (id, name) => join(dataRoot, "runs", id, name);
  const files = [syncRun, asyncRun, centerRun].flatMap((id) => ["report.json", "report.html", "records.json"].map((name) =>
    artifact(id, name)));
  const digests = async () => Promise.all(files.map(async (path) => createHash("sha256").update(await readFile(path)).digest("hex")));
  const before = await digests();
  const tasks = JSON.parse(await readFile(artifact(asyncRun, "external-tasks.json"), "utf8"));
  assert.equal(new Set(tasks.map((task) => task.task_id)).size, 12);
  const sdkTrace = await verifyRealTrace(workbench.url, new URL(traceDemo.url).port);
  const traceBeforeRestart = await fetch(sdkTrace.latest).then(res => res.json());
  await stop(workbench.child);
  const restarted = await start("examples/seven_dimensions/server.py",
    ["--port", new URL(workbench.url).port, "--project-b-data", dataRoot], traceEnv);
  await show(restarted.url + "/#workbench?run_id=" + syncRun);
  await waitFor(() => evaluate("state.report?.run_id === " + JSON.stringify(syncRun)), "shared link to an older Run");
  await evaluate("location.hash = " + JSON.stringify("#workbench?run_id=" + centerRun));
  await waitFor(() => evaluate("state.report?.run_id === " + JSON.stringify(centerRun)), "linked Run in another Suite");
  await evaluate("history.back()");
  await waitFor(() => evaluate("state.report?.run_id === " + JSON.stringify(syncRun)), "browser back to linked Run");
  await show(restarted.url + "/#history");
  const historyRun = (id) => '[data-action="run-detail"][data-id="' + id + '"]';
  const historyFilter = async (selector, value) => {
    await change(selector, value);
    await waitFor(() => evaluate("!state.busy"), "history filter loaded");
  };
  assert.equal(await visible(historyRun(syncRun)), true);
  assert.equal(await visible(historyRun(centerRun)), true);
  assert.equal(await evaluate('document.querySelector("#history-version").disabled'), true);
  await historyFilter("#history-suite", "cc-browser-suite");
  await historyFilter("#history-version", "1");
  assert.equal(await visible(historyRun(centerRun)), true);
  await historyFilter("#history-version", "2");
  assert.equal(await visible(historyRun(centerRun)), false);
  assert.match(await readText("#history-count"), /0 条运行/);
  await historyFilter("#history-suite", "shopping-project10");
  assert.equal(await valueOf("#history-version"), "");
  await historyFilter("#history-mode", "external_http");
  await historyFilter("#history-filter", "completed");
  await waitFor(() => visible(historyRun(syncRun)), "filtered completed shopping runs");
  assert.equal(await visible(historyRun(centerRun)), false);
  assert.equal(await visible(historyRun(cancelledRun)), false);
  await historyFilter("#history-suite", "");
  await historyFilter("#history-mode", "");
  await historyFilter("#history-filter", "");
  await click("#history-start");
  assert.match(await readText("#run-dialog .interface-gap"), /托管沙箱/);
  await click('[data-close="run-dialog"]');
  for (const id of [syncRun, asyncRun, centerRun]) {
    await click(historyRun(id));
    await waitFor(() => visible("#report-link"), "reopened report");
    assert.ok((await evaluate("document.querySelector('#report-link').href")).includes(id));
    await click('[data-view="history"]');
  }
  assert.deepEqual(await digests(), before);
  await click('[data-view="catalog"]');
  assert.match(await readText("#center-suite-table"), /浏览器购物回归集.*已发布/s);
  await click('[data-center-tab="mining"]');
  await change("#center-status-filter", "approved");
  await waitFor(async () => (await readText("#center-candidate-table")).includes("浏览器创建 Case"), "reopened approved candidate");
  assert.deepEqual(await fetch(sdkTrace.latest).then(res => res.json()), traceBeforeRestart);
  await show(sdkTrace.url);
  await waitFor(() => evaluate("Boolean(document.querySelector('#trace-span-content .trace-field'))"), "Span reopened after restart");
  await verifyTrajectoryStates(restarted.url);
  const result = { sync_run_id: syncRun, async_run_id: asyncRun, shopping_run_ids: [syncRun, asyncRun],
    sdk_trace_run_id: sdkTrace.run, trace_id: sdkTrace.ref.trace_id,
    case_center_run_id: centerRun, cancelled_run_id: cancelledRun, mock_generation_batch_sizes: modelRequests,
    sync_cases: 6, async_cases: 6, async_attempts: 12, restart_reopened_all: true, sha256_unchanged: true };
  await writeFile(join(output, "summary.json"), JSON.stringify(result, null, 2) + "\n");
  console.log(JSON.stringify(result));
} catch (error) {
  for (const description of browserErrors) console.error(description);
  if (socket?.readyState === WebSocket.OPEN) {
    console.error(await evaluate("({ hash: location.hash, dialog: document.querySelector('dialog[open] h2')?.textContent, error: document.querySelector('#error-text')?.textContent, centerError: document.querySelector('#center-error:not([hidden])')?.textContent })").catch(() => null));
  }
  throw error;
} finally {
  socket?.close();
  for (const child of children.reverse()) await stop(child);
  localModel.close();
}
