import json
import unittest

from core import generate, grade


class EvalSpecCaseTests(unittest.TestCase):
    def test_generated_case_starts_as_draft_in_dev_split(self):
        case = generate.normalize(
            {
                "kind": "agent",
                "title": "创建订单后的终态",
                "input": "帮我创建一笔订单",
                "expected": {"key_facts": ["已创建"]},
            },
            1,
            ["agent"],
            "llm",
        )

        self.assertEqual(case["status"], "draft")
        self.assertEqual(case["split"], "dev")

    def test_terminal_state_is_compared_deterministically(self):
        case = {
            "expected": {
                "terminal_state": {
                    "order": {"status": "paid", "total": 99},
                    "audit": ["created", "paid"],
                }
            }
        }
        output = json.dumps({
            "order": {"id": "O-1", "status": "paid", "total": 99},
            "audit": ["created", "paid"],
            "extra": True,
        }, ensure_ascii=False)

        result = grade.grade(case, output)

        self.assertTrue(result["passed"])
        self.assertEqual(result["by"], "terminal_state")

    def test_terminal_state_reports_mismatched_path(self):
        case = {"expected": {"terminal_state": {"order": {"status": "paid"}}}}

        result = grade.grade(case, '{"order":{"status":"pending"}}')

        self.assertFalse(result["passed"])
        self.assertIn("order.status", result["reason"])

    def test_summary_excludes_ungraded_cases_from_accuracy(self):
        rows = [
            {"case": {"kind": "model", "difficulty": 1},
             "grade": {"passed": True, "by": "rules"}},
            {"case": {"kind": "rag", "difficulty": 2},
             "grade": {"passed": False, "by": "none"}},
        ]

        summary = grade.summarize(rows)

        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["passed"], 1)
        self.assertEqual(summary["ungraded"], 1)
        self.assertEqual(summary["accuracy"], 1.0)


if __name__ == "__main__":
    unittest.main()
