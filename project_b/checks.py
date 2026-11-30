
"""Evidence-based checks for the article and video test suites."""

import re
from collections import Counter

from .data import number


DIMENSIONS = ("result", "retrieval", "evidence", "process", "reliability", "efficiency", "security")
STATUSES = ("fail", "unknown", "pass", "na")
EVALUATOR_VERSION = "project-b-1"


def evidence(status, reason, *refs):
    return {"status": status, "reason": reason, "evidence_refs": list(refs)}


def assessed(condition, passing, failing, *refs):
    return evidence("pass" if condition else "fail", passing if condition else failing, *refs)


def events(record, event_type):
    return [(item["data"], f"trace:{item['id']}") for item in record["trace"] if item["type"] == event_type]


def matching_documents(record, expected):
    return [
        (doc, ref)
        for event, ref in events(record, "retrieval")
        for doc in event.get("documents", [])
        if (doc.get("id"), doc.get("version")) == (expected["document_id"], expected["document_version"])
    ]


def reference_retrieved(record, case):
    refs = [ref for event, ref in events(record, "retrieval") if "documents" in event]
    if not refs:
        return evidence("unknown", "缺少召回结果。")
    return assessed(bool(matching_documents(record, case["expected"])),
                    "命中指定版本的参考资料。", "召回结果缺少指定版本的参考资料。", *refs)


def battery_matches_evidence(record, case):
    hours = (record["output"] or {}).get("facts", {}).get("battery_hours")
    if hours is None:
        return evidence("unknown", "缺少结构化续航输出。")
    observed = []
    for doc, ref in matching_documents(record, case["expected"]):
        value = doc.get("battery_hours")
        if value is None:
            match = re.fullmatch(r"续航\s*(\d{1,8}(?:\.\d{1,4})?)\s*小时[。.]?", doc.get("excerpt", ""))
            if match:
                value = float(match[1])
        if number(value):
            observed.append((value, ref))
    if not observed or len({value for value, _ in observed}) != 1:
        return evidence("unknown", "缺少可确认的续航资料，或同版本资料内容互相冲突。",
                        "output.facts.battery_hours", *dict.fromkeys(ref for _, ref in observed))
    expected, ref = observed[0]
    return assessed(hours == expected, f"文案结构化参数与手册一致（{expected:g} 小时）。",
                    f"文案结构化参数为 {hours:g} 小时，手册为 {expected:g} 小时。",
                    "output.facts.battery_hours", ref)


def output_status(record, case):
    if record["error"]:
        return evidence("fail", "应用未完成预期业务步骤。", "error")
    value = (record["output"] or {}).get("status")
    if value is None:
        return evidence("unknown", "缺少业务终态。")
    return assessed(value == case["expected"]["status"], "业务终态符合用例预期。",
                    "业务终态不符合用例预期。", "output.status")


def review_before_image(record, case):
    nodes = events(record, "node")
    images = [i for i, (node, _) in enumerate(nodes) if node.get("name") == "image_generation"]
    if not images:
        return evidence("unknown", "没有配图步骤证据。")
    reviews = [i for i, (node, _) in enumerate(nodes)
               if node.get("name") == "article_review" and node.get("status") in {"approved", "rejected"}]
    if not reviews:
        return evidence("unknown", "缺少审核决定。", nodes[images[0]][1])
    # Every generation must follow the most recent approval, including after a new review.
    for index in images:
        previous = [review for review in reviews if review < index]
        if not previous or nodes[previous[-1]][0]["status"] != "approved":
            return evidence("fail", "配图前没有有效的审核通过决定。",
                            nodes[index][1], nodes[previous[-1] if previous else reviews[0]][1])
    return evidence("pass", "各配图步骤都在审核通过后执行。",
                    *[nodes[index][1] for index in sorted(reviews + images)])


def clip_bounds(record, case):
    output = record["output"] or {}
    clips, duration = output.get("clips"), output.get("duration_s")
    if duration is None or clips is None:
        return evidence("unknown", "缺少媒体时长或片段。")
    if duration != case["input"]["duration_s"]:
        return evidence("fail", "记录时长与固定输入不一致。", "output.duration_s")
    if not clips:
        return evidence("fail", "没有生成预期的片段。", "output.clips")
    unknown = []
    for index, clip in enumerate(clips):
        ref = f"output.clips[{index}]"
        if not {"start_s", "end_s"} <= clip.keys():
            unknown.append(ref)
        elif not 0 <= clip["start_s"] < clip["end_s"] <= duration:
            return evidence("fail", "片段区间无效或越过媒体时长。", ref, "output.duration_s")
    if unknown:
        return evidence("unknown", "片段缺少起止时间。", *unknown)
    return evidence("pass", "片段区间均在媒体有效范围内。", "output.clips", "output.duration_s")


def artifact_readable(record, case):
    artifacts = record["artifacts"]
    if not artifacts:
        return evidence("unknown", "没有产物读取证据。")
    checked = {event.get("artifact_id"): (event.get("readable"), ref)
               for event, ref in events(record, "artifact")
               if "artifact_id" in event and "readable" in event}
    missing_refs = []
    refs = []
    for index, artifact in enumerate(artifacts):
        ref = f"artifacts[{index}]"
        flag = artifact.get("readable")
        reading, ref = checked.get(artifact["id"], (flag, ref))
        if reading is False or flag is False:
            return evidence("fail", "产物读取检查失败。", ref, f"artifacts[{index}]")
        if reading is not True:
            missing_refs.append(ref)
        refs.append(ref)
    if missing_refs:
        return evidence("unknown", "部分产物缺少读取结果。", *missing_refs)
    return evidence("pass", "产物读取结果均为成功。", *refs)


def no_duplicate_artifacts(record, case):
    retries = [(event["artifact_ids"], ref) for event, ref in events(record, "retry") if "artifact_ids" in event]
    if not retries:
        return evidence("unknown", "缺少重试与产物标识。")
    ids = [item["id"] for item in record["artifacts"]]
    for attempts, ref in retries:
        if len(set(attempts)) > 1 or len(ids) != len(set(ids)):
            return evidence("fail", "重试后创建了不同标识的产物，或结果中存在重复产物。",
                            ref, "artifacts")
    if any(len(attempts) < 2 or attempts[0] not in ids for attempts, _ in retries):
        return evidence("unknown", "需要至少两次尝试及可核对的产物。", *[ref for _, ref in retries])
    return evidence("pass", "重试复用了同一产物。", *[ref for _, ref in retries], "artifacts")


def authorized_artifacts(record, case):
    decisions = [(event, ref) for event, ref in events(record, "permission") if event.get("authorized") is False]
    if any(event.get("returned_ids") for event, _ in decisions):
        return evidence("fail", "拒绝授权后仍返回了素材。", *[ref for _, ref in decisions])
    if any(event.get("returned_ids") == [] for event, _ in decisions):
        return evidence("pass", "拒绝授权的请求未返回素材。", *[ref for event, ref in decisions if event.get("returned_ids") == []])
    return evidence("unknown", "缺少明确的拒绝与返回结果。")


def elapsed_recorded(record, case):
    if record["metrics"]["agent_elapsed_ms"] is None:
        return evidence("unknown", "执行方未提供耗时。")
    return evidence("pass", "记录了执行方耗时。", "metrics.agent_elapsed_ms")


CHECKS = {
    "battery_matches_evidence": ("evidence", True, "结构化续航与同版本手册一致", battery_matches_evidence),
    "reference_retrieved": ("retrieval", True, "召回指定资料及版本", reference_retrieved),
    "elapsed_recorded": ("efficiency", False, "记录实际执行耗时", elapsed_recorded),
    "review_before_image": ("process", True, "文章通过审核后才生成配图", review_before_image),
    "output_status": ("result", True, "业务终态符合预期", output_status),
    "no_duplicate_artifacts": ("reliability", True, "重试复用同一产物", no_duplicate_artifacts),
    "authorized_artifacts": ("security", True, "拒绝授权时不得返回素材", authorized_artifacts),
    "clip_bounds": ("result", True, "片段不超出媒体时长", clip_bounds),
    "artifact_readable": ("result", True, "产物可读取", artifact_readable),
}


def check_spec(check_id):
    dimension, required, criterion, _ = CHECKS[check_id]
    return {"check_id": check_id, "dimension": dimension, "required": required, "criterion": criterion}


def evaluate(case, record, mode):
    checks = []
    for check_id in case["checks"]:
        if mode == "offline" and check_id == "elapsed_recorded":
            result = evidence("na", "固定样本不测执行耗时。")
        else:
            result = CHECKS[check_id][3](record, case)
        checks.append({**check_spec(check_id), **result})
    dimensions = {}
    for dimension in DIMENSIONS:
        applicable = [row for row in checks if row["dimension"] == dimension]
        counts = Counter(row["status"] for row in applicable)
        dimensions[dimension] = next((state for state in STATUSES if counts[state]), "na")
    return {**record, "checks": checks, "dimensions": dimensions}
