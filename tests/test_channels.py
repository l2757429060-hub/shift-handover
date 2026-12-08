import tempfile
import unittest
from pathlib import Path

from handover.channels import ChannelRegistry


class ChannelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.reg = ChannelRegistry(Path(self.tmp.name) / "channels.json")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_select_prefers_healthy(self) -> None:
        self.reg.add("a:main", weight=1.0)
        self.reg.add("b:main", weight=1.0)
        self.reg.pause("a:main")
        chosen = self.reg.select()
        self.assertEqual(chosen.id, "b:main")

    def test_rate_limit_cools_down(self) -> None:
        self.reg.add("a:main")
        self.reg.report("a:main", False, rate_limited=True, retry_after_s=60)
        ch = self.reg.load()["a:main"]
        self.assertGreater(ch.cooldown_until, 0)
        self.assertIsNone(self.reg.select(exclude=()))

    def test_success_rate_changes_score(self) -> None:
        self.reg.add("good:main")
        self.reg.add("bad:main")
        for _ in range(10):
            self.reg.report("good:main", True)
            self.reg.report("bad:main", False, error="500")
        chosen = self.reg.select()
        self.assertEqual(chosen.id, "good:main")

    def test_daily_quota(self) -> None:
        self.reg.add("limited:main", quota_daily=2)
        self.reg.report("limited:main", True)
        self.reg.report("limited:main", True)
        self.assertIsNone(self.reg.select())

    def test_disabled_channel_is_not_selected(self) -> None:
        self.reg.add("a:main")
        self.reg.enable("a:main", False)
        self.assertIsNone(self.reg.select())


if __name__ == "__main__":
    unittest.main()
