
"""Run the article self-improvement loop over the normal localhost HTTP API."""

import argparse
import json
import sys
import threading
import time
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4

from .mock_article import TEACHING_RULE, make_submission
from .store import write_json


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PREFIX = "/api/v1"
SUITE_ID = "article-smoke"
SUITE_VERSION = "1"


def request(port, method, path, payload=None, key=None, expected=200):
    headers = {}
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if key:
        headers["Idempotency-Key"] = key
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        content = response.read()
        if response.status != expected:
            raise RuntimeError(f"{method} {path} returned {response.status}: {content.decode('utf-8')}")
        return json.loads(content) if response.headers.get_content_type() == "application/json" else content
    finally:
        connection.close()


def wait_for_report(port, run_id):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        status = request(port, "GET", f"{PREFIX}/runs/{run_id}")
        if status["status"] == "completed":
            return request(port, "GET", f"{PREFIX}/runs/{run_id}/report")
        if status["status"] == "failed":
            raise RuntimeError(f"{run_id}: {status['error']}")
        time.sleep(0.1)
    raise TimeoutError(run_id)


def target_status(report):
    return next(check["status"] for case in report["cases"] if case["case_id"] == "product_claim"
                for check in case["checks"] if check["check_id"] == "battery_matches_evidence")


def run_demo(port, output_dir):
    cases = request(port, "GET", f"{PREFIX}/suites/{SUITE_ID}/versions/{SUITE_VERSION}/cases")["items"]
    before = request(port, "GET", f"{PREFIX}/rule-versions/active?workflow=article")
    if before["rules"]:
        raise RuntimeError("演示需要空规则根版本，请启动一个新数据目录。")

    def submit(label, version):
        payload = make_submission(SUITE_ID, SUITE_VERSION, cases, version)
        write_json(output_dir / f"{label}-submission.json", payload)
        job = request(port, "POST", f"{PREFIX}/runs", payload, f"demo-{label}", expected=202)
        return wait_for_report(port, job["run_id"])

    baseline = submit("baseline", before)
    if target_status(baseline) != "fail":
        raise RuntimeError("基线未复现预期的参数错误。")
    version = request(port, "POST", f"{PREFIX}/rule-versions",
                      {"parent_id": before["id"], "source": {
                          "run_id": baseline["run_id"], "case_id": "product_claim",
                          "check_id": "battery_matches_evidence",
                      }, "text": TEACHING_RULE}, "demo-teach", expected=201)
    candidate_version = request(port, "GET", f"{PREFIX}/rule-versions/{version['id']}")
    if request(port, "GET", f"{PREFIX}/rule-versions/active?workflow=article")["id"] != before["id"]:
        raise RuntimeError("候选试跑前提前改变了 active。")
    candidate = submit("candidate", candidate_version)
    runs = {"baseline_run_id": baseline["run_id"], "candidate_run_id": candidate["run_id"]}
    comparison = request(port, "GET", f"{PREFIX}/comparisons?{urlencode(runs)}")
    if comparison["gate"] != "pass" or target_status(candidate) != "pass":
        raise RuntimeError(f"候选回归失败: {comparison['reasons']}")
    write_json(output_dir / "comparison.json", comparison)

    # In the demo this explicit API call represents the operator confirming release.
    activation = request(port, "POST", f"{PREFIX}/rule-versions/{version['id']}/activate", runs, "demo-activate")
    write_json(output_dir / "activation.json", activation)
    after = request(port, "GET", f"{PREFIX}/rule-versions/active?workflow=article")
    following = submit("following", after)
    if (after["id"] != version["id"] or following["rule_version_id"] != activation["active_id"]
            or target_status(following) != "pass"):
        raise RuntimeError("后续任务没有实际使用已启用的规则。")
    if target_status(request(port, "GET", f"{PREFIX}/runs/{baseline['run_id']}/report")) != "fail":
        raise RuntimeError("启用规则意外改动了旧报告。")
    return {
        **runs, "following_run_id": following["run_id"], "environment_id": following["environment_id"],
        "previous_rule_version_id": before["id"], "active_rule_version_id": after["id"],
        "baseline": "fail", "candidate": "pass", "regression": comparison["gate"], "following": "pass",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, help="New directory for runs and exported evidence")
    args = parser.parse_args()
    output_dir = args.output_dir or PROJECT_ROOT / "reports" / "project_b_demo" / uuid4().hex[:12]
    output_dir = output_dir.resolve()
    try:
        output_dir.mkdir(parents=True)
    except FileExistsError:
        parser.error("--output-dir must be a new directory")

    sys.path.insert(0, str(PROJECT_ROOT / "examples" / "seven_dimensions"))
    from server import create_server

    with create_server(port=0, project_b_data=output_dir) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = run_demo(server.server_port, output_dir)
        finally:
            server.shutdown()
            thread.join()
    write_json(output_dir / "demo-summary.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(output_dir)


if __name__ == "__main__":
    main()
