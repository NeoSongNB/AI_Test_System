/* Browser acceptance for the online center, backed by real localhost SDK uploads. */
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdir, mkdtemp, readFile, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { setTimeout as pause } from "node:timers/promises";

const python = process.env.PROJECT_B_TEST_PYTHON || "python";
const chrome = process.env.PROJECT_B_TEST_CHROME ||
  (process.platform === "win32" ? "C:/Program Files/Google/Chrome/Application/chrome.exe" : "chromium");
const output = resolve(process.argv[2] || "reports/online-acceptance");
const profile = await mkdtemp(join(tmpdir(), "project-b-online-chrome-"));
const runtimeErrors = [];

async function waitFor(probe, message, timeout = 20000) {
  const stop = Date.now() + timeout;
  do {
    const result = await probe();
    if (result) return result;
    await pause(150);
  } while (Date.now() < stop);
  throw new Error("Timed out: " + message);
}

await mkdir(output, { recursive: true });
const demo = spawn(python, ["-u", "tests/test_online_center.py"], { env: { ...process.env, PYTHONUTF8: "1" } });
const demoExit = once(demo, "exit");
let stdout = "", stderr = "", browser, socket;
demo.stdout.on("data", (chunk) => { stdout += chunk; });
demo.stderr.on("data", (chunk) => { stderr += chunk; });
let sequence = 0;

async function cdp(method, params = {}) {
  const id = ++sequence;
  return new Promise((done, reject) => {
    const timeout = setTimeout(() => {
      socket.removeEventListener("message", receive);
      reject(new Error("Chrome timed out: " + method));
    }, 15000);
    function receive({ data }) {
      const message = JSON.parse(data);
      if (message.id !== id) return;
      clearTimeout(timeout);
      socket.removeEventListener("message", receive);
      if (message.error) reject(new Error(message.error.message));
      else done(message.result);
    }
    socket.addEventListener("message", receive);
    socket.send(JSON.stringify({ id, method, params }));
  });
}

async function evaluate(expression) {
  const { result, exceptionDetails } = await cdp("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
  if (exceptionDetails) throw new Error(exceptionDetails.exception?.description || exceptionDetails.text);
  return result.value;
}

const sel = (value) => "document.querySelector(" + JSON.stringify(value) + ")";
const text = (value) => evaluate(sel(value) + "?.textContent");
const action = (name, id) => '[data-online-action="' + name + '"]' + (id ? '[data-id="' + id + '"]' : "");
async function click(selector) {
  await waitFor(() => evaluate("Boolean(" + sel(selector) + "?.getClientRects().length && !" + sel(selector) + ".disabled)"), selector);
  await evaluate(sel(selector) + ".click()");
}
async function change(selector, value) {
  await evaluate(`(() => {
    const element = ${sel(selector)};
    element.value = ${JSON.stringify(value)};
    element.dispatchEvent(new Event("change", {bubbles:true}));
  })()`);
}

async function screenshot(name) {
  const png = await cdp("Page.captureScreenshot", { format: "png" });
  await writeFile(join(output, name + ".png"), Buffer.from(png.data, "base64"));
}

try {
  const fixture = await waitFor(() => {
    if (demo.exitCode !== null) throw new Error(stderr || stdout);
    if (stdout.includes("\n")) return JSON.parse(stdout.split("\n")[0]);
  }, "SDK demo server");
  const base = fixture.url;
  async function read(path) {
    const result = await fetch(base + "/api/v1" + path);
    assert.equal(result.status, 200);
    return result.json();
  }
  browser = spawn(chrome, ["--headless=new", "--disable-gpu", "--no-first-run", "--disable-background-networking",
    "--remote-debugging-port=0", "--user-data-dir=" + profile, "--window-size=1400,980", "about:blank"], { stdio: "ignore" });
  let browserError;
  browser.on("error", (error) => { browserError = error; });
  const debugPort = await waitFor(async () => {
    if (browserError) throw browserError;
    return readFile(join(profile, "DevToolsActivePort"), "utf8").then((value) => value.split(/\r?\n/)[0], () => null);
  }, "Chrome startup");
  const targets = await fetch("http://127.0.0.1:" + debugPort + "/json/list").then((response) => response.json());
  socket = new WebSocket(targets.find((target) => target.type === "page").webSocketDebuggerUrl);
  await new Promise((done, reject) => {
    socket.addEventListener("open", done, { once: true });
    socket.addEventListener("error", reject, { once: true });
  });
  socket.addEventListener("message", ({ data }) => {
    const event = JSON.parse(data);
    if (event.method === "Runtime.exceptionThrown") {
      const error = event.params.exceptionDetails;
      runtimeErrors.push(error.exception?.description || error.text);
    }
  });
  await cdp("Runtime.enable");
  await cdp("Page.navigate", { url: base + "/#online" });
  await waitFor(async () => (await text("#online-body"))?.includes("Tool 调用"), "online dashboard");
  assert.match(await text("#online-body"), /调用总数\s*2/);
  assert.match(await text("#online-body"), /任务分组.*?1/s);
  await screenshot("monitoring");
  await click(action("tab", "quality"));
  await click(action("evaluation", fixture.evaluation_id));
  await waitFor(async () => (await text("#online-dialog-content"))?.includes("购物"), "online evaluation evidence");
  assert.match(await text("#online-dialog-content"), /shopping-quality.*失败/s);
  await click(action("evaluation-case-candidate", fixture.evaluation_id));
  await waitFor(async () => (await text("#online-dialog-content"))?.includes("已加入 Case 候选池"), "candidate confirmation");
  const evaluation = await read("/online-evaluations/" + fixture.evaluation_id);
  assert.equal(evaluation.quality, "fail");
  assert.equal((await read("/case-center/candidates/" + evaluation.candidate_id)).status, "pending");
  await screenshot("evaluation");

  await click(action("evaluation-review", fixture.evaluation_id));
  const review = await waitFor(async () => (await read("/online-evaluations/" + fixture.evaluation_id)).review_id,
    "online review queued");
  await click(action("evaluation-open-review", review));
  await waitFor(() => evaluate(sel("#eval-review-target") + ".options.length === 2"), "Rubric loaded in Evaluator center");
  assert.equal(await evaluate(sel("#eval-review-online") + ".value"), review);
  await change("#eval-review-target", "0");
  assert.match(await text("#eval-review-evidence"), /自动评分：失败/);
  assert.ok(await evaluate(`Boolean(${sel('#eval-review-evidence a[href*="' + fixture.trace_id + '"]')})`));
  await change("#eval-review-form [name=reviewer]", "验收评测员");
  await change("#eval-review-form [name=reason]", "人工核对已冻结的测试回答");
  await click("#eval-review-form [type=submit]");
  const human = await waitFor(async () => (await read("/evaluator-center/reviews")).items
    .find((row) => row.target.online_review_id === review), "human verdict persisted");
  assert.equal(human.target.automatic.status, "fail");
  assert.equal(human.human.status, "pass");
  assert.equal((await read("/online-evaluations/" + fixture.evaluation_id)).review_status, "reviewed");
  await screenshot("evaluator-online-review");

  await change("#eval-version-form [name=evaluator_id]", "browser-evaluator");
  await change("#eval-version-form [name=title]", "浏览器验收草稿");
  await change("#eval-version-form [name=rubrics]", JSON.stringify([{category:"must_pass", check:{
    check_id:"shopping-quality", dimension:"result", type:"equals", source:"output.received.message", expected:"偏离预期"
  }}]));
  await click("#eval-version-form [type=submit]");
  const draft = await waitFor(async () => (await read("/evaluator-center/versions")).items
    .find((row) => row.evaluator_id === "browser-evaluator"), "browser draft created");
  await click('[data-eval-edit="' + draft.version_id + '"]');
  await change("#eval-version-form [name=title]", "浏览器修订标准");
  await click("#eval-version-form [type=submit]");
  await waitFor(async () => (await read("/evaluator-center/versions/" + draft.version_id)).title === "浏览器修订标准",
    "browser draft edited");
  await click('[data-eval-publish="' + draft.version_id + '"]');
  await waitFor(async () => (await read("/evaluator-center/versions/" + draft.version_id)).status === "published",
    "browser draft published");
  await waitFor(() => evaluate(sel("#eval-sample-review") + ".options.length === 2"), "human verdict selectable");
  await change("#eval-sample-review", human.review_id);
  await change("#eval-sample-form [name=confirmed_by]", "验收确认人");
  await click("#eval-sample-form [type=submit]");
  await waitFor(async () => (await read("/evaluator-center/calibration/samples")).items.length === 1, "sample confirmed");
  await waitFor(() => evaluate(sel("#eval-calibration-version") + ".options.length === 2"), "published version selectable");
  await change("#eval-calibration-version", draft.version_id);
  await click("#eval-calibration-form [type=submit]");
  await waitFor(async () => (await text("#eval-calibration-result"))?.includes("人机一致率 100%"), "online evidence calibration");
  await screenshot("evaluator-calibration");

  const policies = await read("/sampling-policies");
  const policy = policies.items.find(row => row.id === evaluation.policy_id);
  const updatedPolicy = await fetch(base + "/api/v1/sampling-policies/" + policy.id, {
    method: "PATCH",
    headers: { "Content-Type": "application/json", "Idempotency-Key": crypto.randomUUID() },
    body: JSON.stringify({
      revision: policy.revision, enabled: false,
      evaluator: { suite_id: policy.evaluator.suite_id, suite_version: policy.evaluator.suite_version,
        case_id: policy.evaluator.case_id, evaluator_version_id: draft.version_id },
    }),
  });
  assert.equal(updatedPolicy.status, 200);
  await click('[data-view="online"]');
  await click(action("evaluation", fixture.evaluation_id));
  await click(action("evaluation-rescore-policy", fixture.evaluation_id));
  const rescored = await waitFor(async () => (await read("/online-evaluations")).items.find(
    row => row.parent_id === fixture.evaluation_id && row.status === "completed"), "online rescore with updated policy");
  assert.equal(rescored.quality, "pass");
  assert.equal(rescored.evidence_snapshot_id, evaluation.evidence_snapshot_id);
  assert.equal(rescored.policy_revision, policy.revision + 1);
  await click(action("evaluation", fixture.evaluation_id));
  await waitFor(async () => (await text("#online-dialog-content"))?.includes("shopping-quality"), "original evaluation reopened");
  assert.equal((await read("/online-evaluations/" + fixture.evaluation_id)).quality, "fail");
  await click(action("modal-close"));

  await click('[data-view="catalog"]');
  await click('[data-center-tab="mining"]');
  const candidatePath = "/case-center/candidates/" + evaluation.candidate_id;
  const candidateButton = '[data-center="candidate"][data-id="' + evaluation.candidate_id + '"]';
  await click(candidateButton);
  await click('#center-dialog [data-candidate-trace][href*="' + fixture.trace_id + '"]');
  await waitFor(async () => (await text("#trace-detail-header"))?.includes(fixture.trace_id), "Case candidate to original Trace");
  await click('[data-view="catalog"]');
  await click(candidateButton);
  await waitFor(() => evaluate("document.querySelector('#center-dialog').open"), "reopened candidate review");
  const checks = [{ check_id: "has-output", dimension: "result", type: "exists", source: "output", required: true }];
  await evaluate(sel("#cc-case-checks") + ".value = " + JSON.stringify(JSON.stringify(checks)));
  await click('#center-form [type="submit"]');
  await waitFor(async () => {
    const error = await evaluate("document.querySelector('#center-error').hidden ? '' : document.querySelector('#center-error').textContent");
    assert.equal(error, "");
    return (await read(candidatePath)).status === "approved";
  }, "online candidate approved in Case center");
  await waitFor(async () => (await text("#center-dialog-body"))?.includes("已通过"), "approval shown in browser");
  await screenshot("approved-candidate");
  await click('[data-close="center-dialog"]');

  await click('[data-view="online"]');
  await click(action("tab", "alerts"));
  const toolAlert = await waitFor(async () => (await read("/monitoring/alerts")).items.find((row) => row.rule_id === fixture.alert_rule_id),
    "closed one-minute window and tool alert", 75000);
  await click(action("refresh"));
  await click(action("alert", toolAlert.alert_id));
  await waitFor(async () => (await text("#online-dialog-title")) === "库存工具告警", "tool alert details");
  await click(action("alert-acknowledge", toolAlert.alert_id));
  await waitFor(async () => (await read("/monitoring/alerts/" + toolAlert.alert_id)).status === "acknowledged", "alert acknowledgement");
  await click('#online-dialog-content a[href*="span_id="][href*="' + fixture.trace_id + '"]');
  await waitFor(async () => (await text("#trace-selected-name"))?.includes("库存"), "Trace center target Span");
  await screenshot("alert-span");

  await click('[data-view="online"]');
  await click(action("tab", "patrol"));
  await click(action("run-patrol", fixture.plan_id));
  const patrol = await waitFor(async () => (await read("/patrol-plans/" + fixture.plan_id + "/executions")).items
    .find((row) => row.status === "completed"), "patrol report");
  await click(action("modal-close"));
  await click(action("patrol-history", fixture.plan_id));
  await waitFor(() => evaluate("Boolean(" + sel('#online-dialog-content a[href*="format=html"]') + ")"), "report link");
  const report = await read("/runs/" + patrol.run_id + "/report");
  assert.equal(report.suite_version, "1");
  assert.equal(report.summary.cases.fail, 1);
  assert.ok((await read("/monitoring/alerts")).items.some((row) => row.rule_id === "patrol:" + fixture.plan_id));
  await screenshot("patrol");
  await click(action("modal-close"));

  demo.stdin.write("restart\n");
  await waitFor(() => stdout.includes("restarted"), "workbench restart");
  await cdp("Page.reload", { ignoreCache: true });
  await waitFor(async () => (await text("#online-body"))?.includes("Tool 调用"), "online dashboard after restart");
  assert.equal((await read("/online-evaluations/" + fixture.evaluation_id)).candidate_id, evaluation.candidate_id);
  assert.equal((await read("/evaluator-center/online-reviews/" + review)).review_status, "reviewed");
  assert.equal((await read(candidatePath)).status, "approved");
  assert.equal((await read("/runs/" + patrol.run_id + "/report")).run_id, patrol.run_id);

  await cdp("Emulation.setDeviceMetricsOverride", { width: 390, height: 840, deviceScaleFactor: 1, mobile: true });
  await click(action("tab", "monitor"));
  await waitFor(async () => (await text("#online-body"))?.includes("Tool 调用"), "mobile dashboard");
  const bounds = await evaluate("({screen:document.documentElement.clientWidth, body:document.documentElement.scrollWidth})");
  assert.ok(bounds.body <= bounds.screen, JSON.stringify(bounds));
  assert.equal((await read("/monitoring/overview")).count, 2);
  await screenshot("mobile");
  assert.deepEqual(runtimeErrors, []);
  const summary = { evaluation_id: fixture.evaluation_id, candidate_id: evaluation.candidate_id,
    candidate_approved: true, alert_id: toolAlert.alert_id, patrol_run_id: patrol.run_id, sdk_online_trace_count: 2,
    review_id: review, evaluator_version_id: draft.version_id, online_review_calibrated: true,
    rescored_evaluation_id: rescored.evaluation_id, same_rescore_evidence: true,
    restart_verified: true, viewport: bounds };
  await writeFile(join(output, "summary.json"), JSON.stringify(summary, null, 2) + "\n");
  console.log(JSON.stringify(summary));
} catch (error) {
  if (stderr) console.error(stderr);
  if (runtimeErrors.length) console.error(runtimeErrors);
  if (socket?.readyState === WebSocket.OPEN) await screenshot("failure").catch(() => {});
  throw error;
} finally {
  socket?.close();
  browser?.kill();
  demo.stdin.end();
  await demoExit;
}
