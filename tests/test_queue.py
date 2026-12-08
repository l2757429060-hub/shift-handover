import tempfile
import time
import unittest
from pathlib import Path

from handover.queue import Queue, PENDING, RUNNING, DONE, FAILED


class QueueTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.q = Queue(Path(self.tmp.name) / "queue.db")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_claim_complete(self) -> None:
        tid = self.q.add("echo", ["echo", "hi"])
        task = self.q.claim("w1", lease_s=60)
        self.assertIsNotNone(task)
        self.assertEqual(task["id"], tid)
        self.assertEqual(task["status"], RUNNING)
        self.assertEqual(task["attempts"], 1)
        self.assertEqual(task["cmd"]["argv"], ["echo", "hi"])
        self.assertTrue(self.q.complete(tid, "w1", {"ok": True}))
        self.assertEqual(self.q.get(tid)["status"], DONE)

    def test_priority_order(self) -> None:
        low = self.q.add("low", ["true"], priority=0)
        high = self.q.add("high", ["true"], priority=10)
        first = self.q.claim("w1", lease_s=60)
        self.assertEqual(first["id"], high)
        second = self.q.claim("w1", lease_s=60)
        self.assertEqual(second["id"], low)

    def test_expired_lease_is_reclaimed(self) -> None:
        tid = self.q.add("slow", ["true"], max_attempts=3)
        self.q.claim("w1", lease_s=0.01)
        time.sleep(0.05)
        reclaimed = self.q.reclaim_expired()
        self.assertEqual(reclaimed, [tid])
        self.assertEqual(self.q.get(tid)["status"], PENDING)
        task = self.q.claim("w2", lease_s=60)
        self.assertEqual(task["attempts"], 2)

    def test_retry_budget(self) -> None:
        tid = self.q.add("flaky", ["false"], max_attempts=2)
        self.q.claim("w1", lease_s=60)
        status = self.q.fail(tid, "exit=1")
        self.assertEqual(status, PENDING)
        self.q.claim("w1", lease_s=60)
        status = self.q.fail(tid, "exit=1")
        self.assertEqual(status, FAILED)
        self.assertEqual(self.q.get(tid)["status"], FAILED)

    def test_no_retry_goes_terminal(self) -> None:
        tid = self.q.add("bad", ["false"])
        self.q.claim("w1", lease_s=60)
        status = self.q.fail(tid, "boom", retry=False)
        self.assertEqual(status, FAILED)

    def test_release_does_not_burn_budget_but_status_returns(self) -> None:
        tid = self.q.add("parked", ["true"])
        self.q.claim("w1", lease_s=60)
        self.assertTrue(self.q.release(tid))
        self.assertEqual(self.q.get(tid)["status"], PENDING)

    def test_stats(self) -> None:
        self.q.add("a", ["true"])
        self.q.add("b", ["true"])
        self.q.claim("w1", lease_s=60)
        stats = self.q.stats()
        self.assertEqual(stats["pending"], 1)
        self.assertEqual(stats["running"], 1)
        self.assertEqual(stats["total"], 2)


if __name__ == "__main__":
    unittest.main()
