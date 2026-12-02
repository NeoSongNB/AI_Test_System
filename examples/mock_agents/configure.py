"""Build example configurations for the standalone shopping Mock."""

import argparse
import json


def shopping_config(port, adapter="sync_http"):
    asynchronous = adapter == "async_http"
    config = {
        "agent_id": "mock-shopping-" + ("async" if asynchronous else "sync"),
        "name": "Mock Shopping (" + ("async" if asynchronous else "sync") + ")",
        "adapter_type": adapter,
        "base_url": f"http://127.0.0.1:{port}",
        "session_mode": "session_id",
        "request": {"path": "/api/tasks" if asynchronous else "/api/chat",
                    "input_mapping": {"query": "turn.input"}, "session_field": "conversation"},
        "response": {"output_path": "$.payload.value", "answer_path": "$.payload.value.message",
                     "success_condition": {"path": "$.ok", "equals": True},
                     "evidence": {"trace_path": "$.events",
                                  "trace_mapping": {"id": "event_id", "seq": "order", "type": "kind", "data": "details"},
                                  "metrics_mapping": {"agent_elapsed_ms": "$.usage.elapsed"},
                                  "artifacts_path": "$.attachments", "business_state_path": "$.snapshot"}},
    }
    if asynchronous:
        config["async"] = {"task_id_path": "$.task.key", "status_path": "/api/tasks/{task_id}", "status_field": "$.phase",
                           "status_mapping": {"pending": "queued", "processing": "running", "success": "completed",
                                              "error": "failed", "input": "waiting_input"},
                           "result_path": "/api/tasks/{task_id}/result", "poll_interval_ms": 100, "error_path": "$.reason"}
    return config


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--adapter", choices=("sync_http", "async_http"), default="sync_http")
    options = parser.parse_args()
    print(json.dumps(shopping_config(options.port, options.adapter), ensure_ascii=False, indent=2))
