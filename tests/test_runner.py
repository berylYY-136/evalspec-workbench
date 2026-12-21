import os
import tempfile
import textwrap
import unittest
from pathlib import Path

from core import runner


class PythonRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write_target(self, source):
        path = self.root / "target.py"
        path.write_text(textwrap.dedent(source), encoding="utf-8")
        return str(path)

    def test_python_target_returns_text_through_public_runner(self):
        target = self.write_target(
            """
            def respond(case):
                return {"echo": case["input"]}
            """
        )

        result = runner.run_case(
            {"type": "python", "spec": target}, {"id": "c1", "input": "你好"}
        )

        self.assertIsNone(result["error"])
        self.assertEqual(result["output"], '{"echo": "你好"}')

    def test_python_target_times_out_without_blocking_workbench(self):
        target = self.write_target(
            """
            import time

            def respond(case):
                time.sleep(1)
                return "too late"
            """
        )
        old_timeout = os.environ.get("EVALSPEC_PYTHON_TIMEOUT")
        os.environ["EVALSPEC_PYTHON_TIMEOUT"] = "0.1"
        try:
            result = runner.run_case(
                {"type": "python", "spec": target}, {"id": "c2", "input": ""}
            )
        finally:
            if old_timeout is None:
                os.environ.pop("EVALSPEC_PYTHON_TIMEOUT", None)
            else:
                os.environ["EVALSPEC_PYTHON_TIMEOUT"] = old_timeout

        self.assertEqual(result["output"], "")
        self.assertIn("超时", result["error"])

    def test_python_target_does_not_receive_workbench_api_key_by_default(self):
        target = self.write_target(
            """
            import os

            def respond(case):
                return os.environ.get("EVALSPEC_API_KEY", "")
            """
        )
        old_key = os.environ.get("EVALSPEC_API_KEY")
        os.environ["EVALSPEC_API_KEY"] = "should-not-leak"
        try:
            result = runner.run_case(
                {"type": "python", "spec": target}, {"id": "c3", "input": ""}
            )
        finally:
            if old_key is None:
                os.environ.pop("EVALSPEC_API_KEY", None)
            else:
                os.environ["EVALSPEC_API_KEY"] = old_key

        self.assertIsNone(result["error"])
        self.assertEqual(result["output"], "")


if __name__ == "__main__":
    unittest.main()
