import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


class PublicReleaseHygieneTests(unittest.TestCase):
    def test_sensitive_runtime_files_are_ignored(self):
        ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("workspace/settings.json", ignore)
        self.assertIn("workspace/projects/", ignore)
        self.assertIn("workspace/project.json", ignore)
        self.assertIn("workspace/cases.jsonl", ignore)

    def test_clean_example_workspace_is_available(self):
        self.assertTrue((ROOT / "examples" / "project.example.json").is_file())

    def test_default_port_does_not_conflict_with_assetprep(self):
        app = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn('os.environ.get("EVALSPEC_PORT", "8766")', app)

    def test_case_lifecycle_fields_are_editable_in_ui(self):
        ui = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-f="status"', ui)
        self.assertIn('data-f="split"', ui)
        self.assertIn("status: c.status", ui)
        self.assertIn("split: c.split", ui)


if __name__ == "__main__":
    unittest.main()
