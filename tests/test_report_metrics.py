"""Network-free tests for observed-result metrics."""

import unittest
from project_b.report_metrics import task_metrics


def result(case, index, verdict, kind="submitted"):
    return {"case_id": case, "repeat_index": index, "data_kind": kind,
            "dimensions": {"result": verdict}}


class MetricsTest(unittest.TestCase):
    def test_observed_repeated_completion(self):
        rows = [result("a", 0, "fail"), result("a", 1, "pass"),
                result("b", 0, "pass"), result("b", 1, "unknown"),
                result("c", 0, "fail"), result("c", 1, "fail"),
                result("d", 0, "pass"), result("d", 1, "pass", "fixture"),
                result("e", 0, "pass", "fixture")]
        metrics = task_metrics({"repeat_count": 2}, rows)
        self.assertEqual(metrics["observed_attempts"], 7)
        self.assertEqual(metrics["excluded_attempts"], 2)
        self.assertEqual(metrics["task_completion"]["pass_rate"], 3 / 6)
        self.assertEqual(metrics["task_completion"]["decidable_coverage"], 6 / 7)
        final = metrics["repeated_success"][-1]
        self.assertEqual(final["complete_groups"], 3)
        self.assertEqual(final["pass_at_k"]["statuses"], {"pass": 3, "fail": 1, "unknown": 0, "na": 0})
        self.assertEqual(final["pass_power_k"]["statuses"], {"pass": 0, "fail": 2, "unknown": 2, "na": 0})

    def test_missing_indices_preserve_provable_verdicts(self):
        rows = [result("later-pass", 1, "pass"), result("later-fail", 1, "fail")]
        first, second = task_metrics({"repeat_count": 2}, rows)["repeated_success"]
        self.assertEqual(first["pass_at_k"]["statuses"]["unknown"], 2)
        self.assertEqual(first["pass_power_k"]["statuses"]["unknown"], 2)
        self.assertEqual(second["complete_groups"], 0)
        self.assertEqual(second["pass_at_k"]["statuses"], {"pass": 1, "fail": 0, "unknown": 1, "na": 0})
        self.assertEqual(second["pass_power_k"]["statuses"], {"pass": 0, "fail": 1, "unknown": 1, "na": 0})

    def test_fixture_has_no_observed_rate(self):
        metrics = task_metrics({"data_kind": "fixture"}, [result("a", 0, "pass", "fixture")])
        self.assertIsNone(metrics["task_completion"]["pass_rate"])
        self.assertEqual(metrics["observed_attempts"], 0)


if __name__ == "__main__":
    unittest.main()
