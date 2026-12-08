import tempfile
import unittest
from pathlib import Path

from handover.journal import Journal


class JournalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.j = Journal(Path(self.tmp.name))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_append_writes_both_streams(self) -> None:
        self.j.append("claim", actor="agent-a", task="t1", detail="slot 1")
        self.j.append("done", actor="agent-a", task="t1", detail="finished")
        records = self.j.tail(2)
        self.assertEqual(records[0]["action"], "claim")
        self.assertEqual(len(records), 2)
        events = (Path(self.tmp.name) / "events.log").read_text(encoding="utf-8")
        self.assertIn("EVT=claim", events)

    def test_health_is_clean_by_construction(self) -> None:
        self.j.append("a")
        self.j.append("b")
        health = self.j.health()
        self.assertEqual(health["json_records"], 2)
        self.assertEqual(health["bad_lines"], 0)

    def test_find_filters(self) -> None:
        self.j.append("claim", task="t1")
        self.j.append("claim", task="t2")
        self.j.append("done", task="t1")
        rows = self.j.find(task="t1")
        self.assertEqual(len(rows), 2)


if __name__ == "__main__":
    unittest.main()
