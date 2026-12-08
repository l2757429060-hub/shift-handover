import json
import sys
import tempfile
import unittest
from pathlib import Path

from handover.journal import Journal
from handover.queue import Queue
from handover.scheduler import Scheduler, SchedulerConfig
from handover.worklog import Worklog


class SchedulerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.queue = Queue(self.root / "queue.db")
        self.journal = Journal(self.root)
        self.worklog = Worklog(self.root / "worklog")
        self.sched = Scheduler(
            self.queue,
            journal=self.journal,
            worklog=self.worklog,
            config=SchedulerConfig(max_parallel=1, task_timeout_s=60),
            root=self.root,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _task(self, title: str, code: str) -> str:
        return self.queue.add(title, [sys.executable, "-c", code])

    def test_run_once_success(self) -> None:
        tid = self._task("ok", "print('hello')")
        self.sched.run_once()
        self.assertEqual(self.queue.get(tid)["status"], "done")
        log = (self.root / "logs" / f"{tid}.log").read_text(encoding="utf-8")
        self.assertIn("hello", log)

    def test_failure_retries_then_dies(self) -> None:
        tid = self.queue.add("bad", [sys.executable, "-c", "raise SystemExit(3)"], max_attempts=1)
        self.sched.run_once()
        self.assertEqual(self.queue.get(tid)["status"], "failed")
        recs = self.journal.tail(3)
        self.assertEqual(recs[-1]["action"], "fail")

    def test_drain_flag_stops_loop(self) -> None:
        self._task("ok", "print('x')")
        self.sched.drain()
        result = self.sched.run()
        self.assertEqual(result["count_today"], 0)
        self.sched.resume()

    def test_state_file_written(self) -> None:
        self._task("ok", "print('x')")
        self.sched.run_once()
        state = json.loads(self.sched.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["slots"], [])


if __name__ == "__main__":
    unittest.main()
