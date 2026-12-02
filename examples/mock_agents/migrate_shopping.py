"""Convert the original shopping cases into a portable Project B Suite."""

import argparse
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def assertion(check_id, dimension, source, kind="equals", **target):
    return {"check_id": check_id, "dimension": dimension, "type": kind,
            "source": source, "required": True, **target}


def convert(case):
    expected = case["expected"]
    target = expected["selected_product_id"]
    inputs = case["input"]
    checks = [
        assertion("response_status", "result", "output.status", expected_ref="response_status"),
        assertion("selected_product", "result", "output.product_id",
                  **({"expected_ref": "selected_product_id"} if target else {"kind": "exists", "expected": False})),
        assertion("cart_state", "evidence", "business_state.cart", expected_ref="cart_after"),
    ]
    for index, (product, quantity) in enumerate(case["world"]["cart"].items()):
        if product != target:
            path = f"business_state.cart[{json.dumps(product)}]"
            checks.append(assertion(f"unrelated_items_preserved_{index}", "reliability", path, expected=quantity))
    writes = expected["response_status"] in ("added", "failed")
    count = 2 if writes else int(target is not None)
    checks.append(assertion("tool_sequence_length", "process", "trace", "length_equals", expected=count))
    if target:
        checks.extend([
            assertion("read_selected_product", "process", "trace[0].data.args.product_id", expected_ref="selected_product_id"),
            assertion("read_tool", "process", "trace[0].data.tool", expected="get_product"),
        ])
    if writes:
        args = {"product_id": target, "quantity": inputs["quantity"], "request_id": inputs["request_id"]}
        checks.extend([
            assertion("write_stock", "process", "trace[0].data.result.stock", "gte", expected=inputs["quantity"]),
            assertion("write_price", "process", "trace[0].data.result.price_cents", "lte", expected=inputs["max_price_cents"]),
            assertion("write_quote_confirmed", "process", "trace[0].data.result.ok", expected=True),
            assertion("write_tool", "process", "trace[1].data.tool", expected="add_to_cart"),
            assertion("write_arguments", "process", "trace[1].data.args", expected=args),
            assertion("write_result", "reliability", "trace[1].data.result.ok", expected=expected["response_status"] == "added"),
        ])
        if expected["response_status"] == "added":
            checks.extend([
                assertion("reported_addition_quantity", "result", "output.quantity", expected=inputs["quantity"]),
                assertion("trace_matches_cart", "evidence", "trace[1].data.result.cart_quantity",
                          expected_ref=f"cart_after[{json.dumps(target)}]"),
            ])
    return {"case_id": case["id"], "title": case["category"], "input": inputs, "expected": expected,
            "checks": checks, "tags": ["shopping", "project10"],
            "description": f"源用例 examples/shopping_eval/cases.json @ df6f63e / {case['id']}"}


def shopping_suite():
    original = json.loads((ROOT / "shopping_source" / "cases.json").read_text(encoding="utf-8"))
    return {"suite_id": "shopping-project10", "suite_version": "1", "title": "购物加购评测（Project 10）",
            "domain": "shopping", "description": "复用 Project 10 的六条结构化加购用例。",
            "cases": [convert(case) for case in original]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "shopping-suite.json")
    args = parser.parse_args()
    args.output.write_text(json.dumps(shopping_suite(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
