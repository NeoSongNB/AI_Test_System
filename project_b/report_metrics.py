"""Pure observed-result report metrics, independent of execution services."""

from collections import Counter, defaultdict

STATUSES = ("fail", "unknown", "pass", "na")


def rates(counts):
    decided = counts["pass"] + counts["fail"]
    relevant = decided + counts["unknown"]
    return {"pass_rate": counts["pass"] / decided if decided else None,
            "decidable_coverage": decided / relevant if relevant else None}


def distribution(values):
    counts = Counter(values)
    return {status: counts[status] for status in STATUSES}


# Only real submitted/external executions enter observed-business metrics. Fixtures
# keep their existing diagnostic results but never inflate runtime quality.
OBSERVED_KINDS = {"submitted", "external_http"}


def task_metrics(status, rows):
    """Describe *observed* result checks, rather than estimate unseen success.

    A pass in the result dimension is evidence of the configured task goal,
    not necessarily independently verified business completion. Group by case
    and evaluate the first k planned trial indices, never pick the best trials.
    Unknown/NA/missing evidence is not silently treated as failure or success.
    """
    observed = [row for row in rows if row.get("data_kind", status.get("data_kind")) in OBSERVED_KINDS]
    groups = defaultdict(dict)
    for row in observed:
        index = row.get("repeat_index", 0)
        groups[row["case_id"]][index] = row.get("dimensions", {}).get("result", "unknown")
    counts = distribution(row.get("dimensions", {}).get("result", "unknown") for row in observed)
    repeat = status.get("repeat_count", 1)
    planned = repeat if type(repeat) is int and 1 <= repeat <= 10 else 1
    series = []
    for k in range(1, planned + 1):
        any_pass, all_pass = [], []
        complete = 0
        for attempts in groups.values():
            if any(index not in attempts for index in range(k)):
                any_pass.append("unknown")
                all_pass.append("unknown")
                continue
            complete += 1
            values = [attempts[index] for index in range(k)]
            if all(value == "na" for value in values):
                any_pass.append("na")
                all_pass.append("na")
                continue
            any_pass.append("pass" if "pass" in values else "fail" if all(v == "fail" for v in values) else "unknown")
            all_pass.append("fail" if "fail" in values else "pass" if all(v == "pass" for v in values) else "unknown")
        at_counts, power_counts = distribution(any_pass), distribution(all_pass)
        series.append({"k": k, "cases": len(groups), "complete_groups": complete,
                       "pass_at_k": {"statuses": at_counts, **rates(at_counts)},
                       "pass_power_k": {"statuses": power_counts, **rates(power_counts)}})
    return {
        "scope": "observed_result_dimension",
        "observed_attempts": len(observed), "excluded_attempts": len(rows) - len(observed),
        "task_completion": {"statuses": counts, **rates(counts)},
        "repeated_success": series,
        "note": "仅统计已记录的真实/提交执行的结果维度；非客观业务成功率。通过率分母为已判定样本，覆盖率单列；不包含 Fixture。"
    }
