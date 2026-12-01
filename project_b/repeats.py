"""Reliability summaries for batches of repeated case results."""

from collections import Counter, defaultdict


def add_repeat_metrics(results):
    """Describe observed repeated runs, without claiming general reliability."""
    groups = defaultdict(list)
    for row in results:
        groups[(row["source"], row["case_id"])].append(row)
    for (source, _), rows in groups.items():
        outcomes = Counter(next(d["status"] for d in r["dimensions"] if d["key"] == "result") for r in rows)
        passed, count = outcomes.get("pass", 0), len(rows)
        status, reason = "unknown", "只有一次，尚未检验重复表现。"
        if source != "live":
            reason = "离线fixture不用于评估真实模型稳定性。"
        elif count >= 2:
            status = "fail" if outcomes.get("fail") else "unknown" if outcomes.get("unknown") else "pass"
            reason = f"本批{count}次场景验收通过{passed}次；教学标准为全部达标，仅代表本批条件。"
        for row in rows:
            dimension = next(d for d in row["dimensions"] if d["key"] == "reliability")
            for check in dimension["checks"]:
                if check["name"] == "重复运行稳定性":
                    check.update(status=status, reason=reason)
            dimension["metrics"]["repeated_case"] = {
                "runs": count, "source": source,
                "scenario_pass_rate": passed / count if source == "live" and count >= 2 else None,
                "result_status_counts": dict(outcomes), "scope": "仅本批相同场景，不等于生产可靠性"}
            states = [c["status"] for c in dimension["checks"]]
            dimension["status"] = next((s for s in ("fail", "unknown", "pass") if s in states), "na")
            dimension["summary"] = "；".join(f"{s}: {states.count(s)}" for s in ("pass", "fail", "unknown", "na") if s in states)
