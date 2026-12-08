import json
import tempfile
import time
import unittest
from pathlib import Path

from handover.locks import LockTimeout, RepoLock


class LockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "repo.lock"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_acquire_and_release(self) -> None:
        lock = RepoLock(self.path)
        lock.acquire("agent-a")
        self.assertTrue(self.path.exists())
        self.assertTrue(lock.release())
        self.assertFalse(self.path.exists())

    def test_second_holder_times_out(self) -> None:
        a = RepoLock(self.path)
        b = RepoLock(self.path)
        a.acquire("agent-a")
        with self.assertRaises(LockTimeout):
            b.acquire("agent-b", wait_s=0)
        a.release()

    def test_stale_lock_is_reclaimed(self) -> None:
        self.path.write_text(
            json.dumps({"by": "dead", "pid": 999999, "token": "old", "acquired_at": 1}),
            encoding="utf-8",
        )
        lock = RepoLock(self.path, stale_s=60)
        data = lock.acquire("agent-b")
        self.assertEqual(data["by"], "agent-b")
        history = (self.path.with_suffix(".history.jsonl")).read_text(encoding="utf-8")
        self.assertIn("reclaim", history)

    def test_release_by_non_holder_is_refused(self) -> None:
        lock = RepoLock(self.path)
        lock.acquire("agent-a")
        other = RepoLock(self.path)
        other.token = "not-the-token"
        self.assertFalse(other.release())


if __name__ == "__main__":
    unittest.main()
