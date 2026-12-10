"""Execute one frozen external HTTP Case and build a first-phase record."""

from time import monotonic
from uuid import uuid4

from .agent_adapters import ADAPTERS, ExecutionResult
from .agent_registry import METRICS
from .agent_http import AgentError
from .assertions import MISSING, json_value
from .records import MAX_ATTEMPTS, MAX_REPEATS, normalize_record, normalize_trace, quantity
from .store import ApiError, invalid, now


MODE = "external_http"


def execution_plan(suite, config, repeat, environment_id=None):
    if type(repeat) is not int or not 1 <= repeat <= MAX_REPEATS:
        raise invalid(f"repeat_count 须在 1 到 {MAX_REPEATS} 之间。")
    cases = [case for case in suite["cases"] if case["enabled"]]
    if not cases or len(cases) * repeat > MAX_ATTEMPTS:
        raise invalid(f"运行须包含启用用例且执行次数不得超过 {MAX_ATTEMPTS}。")
    if config["session_mode"] == "stateless" and any(len(case["turns"]) > 1 for case in cases):
        raise invalid("当前 Agent 为 stateless，无法执行需要上下文的多轮用例。")
    environment = environment_id or f"{config['agent_id']}-v{config['config_version']}"
    return [{"case_id": case["case_id"], "repeat_index": index, "environment_id": environment, "data_kind": MODE}
            for case in cases for index in range(repeat)]


def combine_trace(traces):
    if any(trace is None for trace in traces):
        return [], False
    if len(traces) == 1:
        return traces[0], True
    result = []
    for index, trace in enumerate(traces):
        for event in trace:
            result.append({**event, "id": f"{index}:{event['id']}", "seq": len(result)})
    return normalize_trace(result), True


def combine_metrics(results):
    metrics = {}
    for key in METRICS:
        values = [result.metrics.get(key) for result in results]
        metrics[key] = None
        if all(value is not None for value in values):
            try:
                metrics[key] = quantity(sum(values), key, key != "agent_cost")
            except ApiError:
                pass
    return metrics


def agent_input(case, value, session_id, history):
    return {"case": {"input": case["input"], "context": case.get("context", {}),
                     "environment": case.get("environment", {}).get("public", {})},
            "turn": {"input": value}, "session_id": session_id, "history": history}


def execute_case(plan, case, suite, config, secret, submitted, capture=None):
    session_id = uuid4().hex
    start = monotonic()
    started_at = now()
    deadline = start + config["timeout"]["execution_timeout_ms"] / 1000
    turns, results, history = [], [], []
    inputs = case["turns"] or [case["input"]]
    for index, value in enumerate(inputs):
        if monotonic() >= deadline:
            break
        started_turn = monotonic()
        context = agent_input(case, value, session_id, history)
        trace_headers = capture.headers(index) if capture else None
        adapter = ADAPTERS[config["adapter_type"]](config, secret, deadline, lambda identity: submitted(index, identity),
                                                   trace_headers)
        try:
            prepared = adapter.prepare(context)
            submission = adapter.submit(prepared)
            response = adapter.wait(submission)
            result = adapter.collect(response)
        except AgentError as exc:
            result = ExecutionResult(error=exc)
        if capture:
            capture.collect(trace_headers, result)
        output = None if result.output is MISSING else result.output
        turn = {"turn_index": index, "input": value, "output": output,
                "elapsed_ms": round((monotonic() - started_turn) * 1000),
                "http_elapsed_ms": adapter.transport.elapsed_ms, "http_status": adapter.transport.last_status,
                "external_task_id": adapter.task_id, "external_status": adapter.external_status,
                "observed_output": result.output is not MISSING,
                "error": result.error.record() if result.error else None}
        try:
            json_value([*turns, turn], 384 * 1024, "turns")
        except ApiError:
            result.error = AgentError("TURN_RECORD_LIMIT", "多轮累计输入和输出超过 384 KiB。")
            results.append(result)
            break
        turns.append(turn)
        results.append(result)
        if result.error:
            break
        if config["session_mode"] == "history":
            history.extend([{"role": "user", "content": value}, {"role": "assistant", "content": output}])

    final = results[-1] if results else ExecutionResult()
    error = final.error
    if not error and len(turns) != len(inputs):
        error = AgentError("AGENT_EXECUTION_TIMEOUT", "运行超过执行时限。")
    error_data = error.record() if error else None
    issues = {str(index): result.issues for index, result in enumerate(results) if result.issues}
    try:
        trace, observed_trace = combine_trace([result.trace for result in results]) if results else ([], False)
    except ApiError:
        trace, observed_trace = [], False
        issues["trace"] = "累计 Trace 超出记录限制。"
    metrics = combine_metrics(results) if results else dict.fromkeys(METRICS)
    observation = {"input_output": final.output is not MISSING, "trace": observed_trace,
                   "token_usage": metrics["agent_tokens"] is not None,
                   "cost": metrics["agent_cost"] is not None,
                   "business_state": final.business_state is not MISSING, "artifacts": final.artifacts is not None}
    execution = {"status": "failed" if error else "completed", "started_at": started_at, "finished_at": now(),
                 "elapsed_ms": round((monotonic() - start) * 1000),
                 "http_elapsed_ms": sum(turn["http_elapsed_ms"] for turn in turns),
                 "http_status": turns[-1]["http_status"] if turns else None,
                 "external_status": turns[-1]["external_status"] if turns else None, "error": error_data}
    raw = {**plan, "source_task_id": "external-" + session_id, "input": case["input"],
           "output": None if final.output is MISSING else final.output,
           "turns": turns, "trace": trace, "metrics": metrics, "artifacts": final.artifacts or [],
           "business_state": None if final.business_state is MISSING else final.business_state,
           "observation": observation, "execution": execution}
    record = normalize_record(raw, case, suite, None, MODE, plan["repeat_index"])
    record.update(run_id=plan["run_id"], session_id=session_id, answer=final.answer, evidence_issues=issues)
    return capture.freeze(record) if capture else record
