
"""Compare completed runs and decide whether a candidate can be activated."""


COMPARABLE_FIELDS = (
    "suite_id", "suite_version", "workflow", "mode", "environment_id",
    "evaluator_version", "judge_profile",
)


def checks_by_id(report):
    return {(row["case_id"], check["check_id"]): check
            for row in report["cases"] for check in row["checks"]}


def compare(baseline, candidate, version, suite):
    before, after = checks_by_id(baseline), checks_by_id(candidate)
    reasons = [f"{field} 不一致。" for field in COMPARABLE_FIELDS if baseline[field] != candidate[field]]
    if before.keys() != after.keys():
        reasons.append("检查项集合不一致。")
    if baseline["mode"] == "offline" or candidate["mode"] == "offline":
        reasons.append("固定样本不能证明候选实际运行效果。")
    source = version["source"]
    if (version["parent_id"] != baseline["rule_version_id"]
            or source is None or source["run_id"] != baseline["run_id"]):
        reasons.append("候选来源或父版本与这次基线不一致。")
    if ({row["source_task_id"] for row in baseline["cases"]}
            & {row["source_task_id"] for row in candidate["cases"]}):
        reasons.append("基线和候选必须来自独立的来源任务。")

    changes = []
    for case_id, check_id in sorted(before.keys() & after.keys()):
        old, new = before[(case_id, check_id)], after[(case_id, check_id)]
        if old["status"] != new["status"]:
            changes.append({"case_id": case_id, "check_id": check_id,
                            "before": old["status"], "after": new["status"],
                            "before_refs": old["evidence_refs"], "after_refs": new["evidence_refs"]})
    result = {"baseline_run_id": baseline["run_id"], "candidate_run_id": candidate["run_id"],
              "comparable": not reasons, "gate": "inconclusive", "reasons": reasons, "changes": changes}
    if reasons:
        return result

    failures, unknowns = [], []
    target = (source["case_id"], source["check_id"])
    if target not in after or before[target]["status"] != "fail":
        unknowns.append("没有找到基线中失败的来源检查。")
    elif after[target]["status"] == "fail":
        failures.append("来源题仍未修复。")
    elif after[target]["status"] != "pass":
        unknowns.append("来源题缺少修复证据。")

    for identity, check in after.items():
        label = "/".join(identity)
        previous, status = before[identity]["status"], check["status"]
        if status == "fail" and (previous != "fail" or (check["required"] and check["dimension"] == "security")):
            failures.append(f"{label} 新增失败或权限必测项未通过。")
        elif (previous == "pass" and status in {"unknown", "na"}) or (check["required"] and status == "unknown"):
            unknowns.append(f"{label} 缺少可判定证据。")
        elif check["required"] and check["dimension"] == "security" and status != "pass":
            unknowns.append(f"{label} 无法确认权限必测项通过。")

    source_case = next((case for case in suite["cases"] if case["case_id"] == target[0]), None)
    guards = [case for case in suite["cases"]
              if source_case and case["case_id"] != target[0] and case["input_ref"] != source_case["input_ref"]
              and case["input"] != source_case["input"] and target[1] in case.get("guard_for", [])]
    if not guards:
        unknowns.append("套题缺少不同输入的独立保护题。")
    for case in guards:
        guard = after.get((case["case_id"], target[1]))
        if guard and guard["status"] == "fail":
            failures.append(f"保护题 {case['case_id']} 未通过。")
        elif not guard or guard["status"] != "pass":
            unknowns.append(f"保护题 {case['case_id']} 缺少通过证据。")

    result.update(gate="fail" if failures else "inconclusive" if unknowns else "pass",
                  reasons=failures + unknowns)
    return result
