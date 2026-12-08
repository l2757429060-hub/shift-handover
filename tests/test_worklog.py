import tempfile
import unittest
from pathlib import Path

from handover.worklog import Worklog


class WorklogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.wl = Worklog(Path(self.tmp.name) / "worklog")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_checkpoint_requires_next_action(self) -> None:
        self.wl.open("t1", goal="ship it", accept=["tests pass"])
        with self.assertRaises(ValueError):
            self.wl.checkpoint("t1", phase="build", did="wrote code", next_actions=[])
        with self.assertRaises(ValueError):
            self.wl.checkpoint("t1", phase="build", did="", next_actions=["run tests"])

    def test_checkpoint_records_state(self) -> None:
        self.wl.open("t1", goal="ship it")
        data = self.wl.checkpoint(
            "t1",
            phase="test",
            did="wrote module and first test",
            next_actions=["run pytest", "fix failures"],
            files=["handover/queue.py"],
        )
        self.assertEqual(data["state"]["status"], "in_progress")
        self.assertEqual(data["state"]["next"], "run pytest")
        self.assertEqual(len(data["segments"]), 1)

    def test_capsule_keeps_tail_under_pressure(self) -> None:
        self.wl.open("t1", goal="g" * 400)
        self.wl.checkpoint(
            "t1",
            phase="build",
            did="did a lot of work " * 50,
            next_actions=["step one", "step two", "step three"],
            files=[f"file{i}.py" for i in range(20)],
        )
        text = self.wl.capsule("t1", max_chars=400)
        self.assertIn("Next actions", text)
        self.assertIn("step one", text)
        self.assertIn("Full log", text)
        self.assertLessEqual(len(text), 400 + 60)

    def test_capsule_empty_for_unknown_task(self) -> None:
        self.assertEqual(self.wl.capsule("nope"), "")

    def test_close(self) -> None:
        self.wl.open("t1")
        self.wl.close("t1", summary="done")
        self.assertEqual(self.wl.load("t1")["state"]["status"], "done")

    def test_timeline_and_active(self) -> None:
        self.wl.open("t1", title="one")
        self.wl.checkpoint("t1", phase="p", did="d", next_actions=["n"])
        self.assertIn("t1", self.wl.timeline("t1"))
        active = self.wl.active()
        self.assertEqual(active[0]["task"], "t1")


if __name__ == "__main__":
    unittest.main()
