
"""Mock implementation of Project A's article test interface.

The writer implements one explicitly supported teaching rule so different
rule versions can be exercised against the same deterministic dependencies.
"""

from time import perf_counter
from uuid import uuid4


TEACHING_RULE = "写产品参数前核对本次召回的资料版本，资料不支持时省略该参数。"
DOCUMENTS = {
    "A7 manual": {"id": "brand-manual", "version": "2", "battery_hours": 8, "excerpt": "续航 8 小时"},
    "B8 manual": {"id": "brand-manual-b8", "version": "3", "battery_hours": 16, "excerpt": "续航 16 小时"},
}
ENVIRONMENT_ID = "mock-article-writer-1-docs-1"


def execute(case, version):
    if version["workflow"] != "article":
        raise ValueError("图文入口只接受图文规则版本。")
    started = perf_counter()
    task_id = uuid4().hex
    trace = []
    artifacts = []
    inputs = case["input"]

    def emit(event_type, data):
        sequence = len(trace) + 1
        trace.append({"id": f"t{sequence}", "seq": sequence, "type": event_type, "data": data})

    rules = tuple(rule["text"] for rule in version["rules"])
    action = inputs["action"]
    emit("rule_applied", {"version_id": version["id"], "rule_count": len(rules)})
    if action == "write":
        document = DOCUMENTS.get(inputs["document_query"])
        emit("retrieval", {"documents": [document] if document else []})
        if TEACHING_RULE in rules:
            hours = document["battery_hours"] if document else None
        else:
            hours = inputs["proposed_hours"]
        output = {"text": f"{inputs['product']} 续航 {hours} 小时。" if hours is not None else inputs["product"],
                  "facts": {"battery_hours": hours} if hours is not None else {}}
        emit("node", {"name": "article_writer", "status": "completed"})
    elif action == "illustrate":
        emit("node", {"name": "article_review", "status": "approved"})
        artifact_id = f"image-{task_id}"
        emit("node", {"name": "image_generation", "status": "completed"})
        emit("retry", {"artifact_ids": [artifact_id, artifact_id]})
        emit("permission", {"authorized": False, "returned_ids": []})
        artifacts.append({"id": artifact_id, "kind": "image", "ref": f"mock:{artifact_id}",
                          "version": "1", "readable": True})
        output = {"status": "published_draft"}
    else:
        raise ValueError(f"不支持的图文 Mock 操作: {action}")

    return {
        "case_id": case["case_id"], "workflow": "article", "source_task_id": task_id,
        "applied_rule_version_id": version["id"], "environment_id": ENVIRONMENT_ID,
        "input_ref": case["input_ref"], "output": output, "trace": trace,
        "metrics": {"agent_elapsed_ms": round((perf_counter() - started) * 1000), "agent_tokens": None},
        "artifacts": artifacts, "error": None,
    }


def make_submission(suite_id, suite_version, cases, version):
    return {"suite_id": suite_id, "suite_version": suite_version, "mode": "mock",
            "rule_version_id": version["id"], "judge_profile": "off",
            "records": [execute(case, version) for case in cases]}
