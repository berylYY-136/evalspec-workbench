import copy
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from core import store


class ProjectStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_work = store.WORK
        self.original_proj = store.PROJ
        store.WORK = Path(self.tmp.name)
        store.PROJ = store.WORK / "project.json"

    def tearDown(self):
        store.WORK = self.original_work
        store.PROJ = self.original_proj
        self.tmp.cleanup()

    def test_concurrent_updates_preserve_both_changes(self):
        store.save(store._default())
        first_loaded = threading.Event()
        release_first = threading.Event()

        def set_requirement(state):
            first_loaded.set()
            release_first.wait(timeout=2)
            state["requirement"] = "公开仓库"

        def set_concurrency(state):
            state["concurrency"] = 4

        first = threading.Thread(target=lambda: store.update(set_requirement))
        first.start()
        self.assertTrue(first_loaded.wait(timeout=2))
        second = threading.Thread(target=lambda: store.update(set_concurrency))
        second.start()
        second.join(timeout=2)
        release_first.set()
        first.join(timeout=2)

        saved = store.load()
        self.assertEqual(saved["requirement"], "公开仓库")
        self.assertEqual(saved["concurrency"], 4)

    def test_failed_replace_keeps_previous_project_readable(self):
        original = store._default()
        original["requirement"] = "保留我"
        store.save(copy.deepcopy(original))

        real_replace = os.replace
        try:
            os.replace = lambda *_: (_ for _ in ()).throw(OSError("disk error"))
            with self.assertRaises(OSError):
                changed = copy.deepcopy(original)
                changed["requirement"] = "不要写入"
                store.save(changed)
        finally:
            os.replace = real_replace

        self.assertEqual(store.load()["requirement"], "保留我")

    def test_old_cases_receive_lifecycle_defaults_on_load(self):
        store.WORK.mkdir(parents=True, exist_ok=True)
        store.PROJ.write_text(
            json.dumps({"cases": [{"id": "legacy-1", "title": "旧用例"}]}),
            encoding="utf-8",
        )

        case = store.load()["cases"][0]

        self.assertEqual(case["status"], "draft")
        self.assertEqual(case["split"], "dev")


if __name__ == "__main__":
    unittest.main()
