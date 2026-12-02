/* Browser acceptance for the workbench, using a separate Python Mock process. */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { existsSync } from "node:fs";
import { mkdir, mkdtemp, readFile, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { once } from "node:events";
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

async function start(file, args) {
  const child = spawn(python, ["-u", file, ...args], { env: { ...process.env, PYTHONUTF8: "1" } });
  children.push(child);
  let stdout = "";
  let failure = "";
  child.stdout.on("data", (chunk) => { stdout += chunk; });
  child.stderr.on("data", (chunk) => { failure += chunk; });
  child.on("error", (error) => { failure = error.message; });
  const url = await waitFor(() => {
    if (child.exitCode !== null || failure) throw new Error(failure || "Server exited");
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
    ";el.dispatchEvent(new Event('change',{bubbles:true}));return true})()");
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
  await change("#suite-select", "trajectory-demo@1");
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

  const bulkTrace = Array.from({length:500},(_,i)=>({id:`step-${i}`,seq:i,type:"message",data:{role:"assistant",content:`Step ${i}`}}));
  const large = await post("/runs",{suite_id:suite.suite_id,suite_version:"1",mode:"fixture",judge_profile:"off",repeat_count:10,
    fixtures:[{case_id:"steps",output:"已确认",trace:bulkTrace}]});
  await waitFor(async()=> (await fetch(url+"/api/v1/runs/"+large.run_id).then(res=>res.json())).status === "completed", "ten repeat / 500 event fixture");
  await show(url+"/?large-explanation#history");
  await change("#suite-select","trajectory-demo@1");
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

try {
  await mkdir(output, { recursive: true });
  assert.ok(!existsSync(join(dataRoot, "runs")), "Pass a new verification output directory");
  const mock = await start("examples/mock_agents/shopping_agent_server.py", ["--port", "0"]);
  const port = new URL(mock.url).port;
  const workbench = await start("examples/seven_dimensions/server.py", ["--port", "0", "--project-b-data", dataRoot]);
  await connectBrowser();
  await show(workbench.url + "/#agents");
  const sync = await configuration(port, "sync_http");
  const asyncConfig = await configuration(port, "async_http");
  await register(sync);
  await register(asyncConfig);
  assert.match(await readText("#agent-rows"), /Mock Shopping \(sync\).*Mock Shopping \(async\)|Mock Shopping \(async\).*Mock Shopping \(sync\)/s);

  await click('[data-action="edit-agent"][data-id="' + sync.agent_id + '"]');
  await waitFor(() => visible("#agent-version"), "Agent version editor");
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
  const artifact = (id, name) => join(dataRoot, "runs", id, name);
  const files = [syncRun, asyncRun].flatMap((id) => ["report.json", "report.html", "records.json"].map((name) =>
    artifact(id, name)));
  const digests = async () => Promise.all(files.map(async (path) => createHash("sha256").update(await readFile(path)).digest("hex")));
  const before = await digests();
  const tasks = JSON.parse(await readFile(artifact(asyncRun, "external-tasks.json"), "utf8"));
  assert.equal(new Set(tasks.map((task) => task.task_id)).size, 12);
  await stop(workbench.child);
  const restarted = await start("examples/seven_dimensions/server.py",
    ["--port", new URL(workbench.url).port, "--project-b-data", dataRoot]);
  await show(restarted.url + "/#history");
  for (const id of [syncRun, asyncRun]) {
    await click('[data-action="run-detail"][data-id="' + id + '"]');
    await waitFor(() => visible("#report-link"), "reopened report");
    assert.ok((await evaluate("document.querySelector('#report-link').href")).includes(id));
    await click('[data-view="history"]');
  }
  assert.deepEqual(await digests(), before);
  await verifyTrajectoryStates(restarted.url);
  const result = { sync_run_id: syncRun, async_run_id: asyncRun, shopping_run_ids: [syncRun, asyncRun],
    sync_cases: 6, async_cases: 6, async_attempts: 12, restart_reopened_both: true, sha256_unchanged: true };
  await writeFile(join(output, "summary.json"), JSON.stringify(result, null, 2) + "\n");
  console.log(JSON.stringify(result));
} finally {
  socket?.close();
  for (const child of children.reverse()) await stop(child);
}
