import unittest

from handover.pushguard import (
    AUTH,
    CONFIG,
    NETWORK_DOWN,
    PROTECTED,
    REJECTED,
    UNKNOWN,
    classify,
)


class ClassifyTests(unittest.TestCase):
    def test_auth(self) -> None:
        self.assertEqual(classify("fatal: Authentication failed for 'https://github.com/x/y'"), AUTH)
        self.assertEqual(classify("remote: HTTP Basic: Access denied (403)"), AUTH)

    def test_protected(self) -> None:
        self.assertEqual(classify("! [remote rejected] main -> main (protected branch hook declined)"), PROTECTED)

    def test_rejected(self) -> None:
        self.assertEqual(classify("! [rejected] main -> main (non-fast-forward)"), REJECTED)

    def test_network(self) -> None:
        self.assertEqual(classify("fatal: unable to access: Could not resolve host: github.com"), NETWORK_DOWN)
        self.assertEqual(classify("Connection timed out after 30000 ms"), NETWORK_DOWN)

    def test_config(self) -> None:
        self.assertEqual(classify("fatal: '/tmp/x.git' does not appear to be a git repository"), CONFIG)

    def test_unknown(self) -> None:
        self.assertEqual(classify("something unexpected happened"), UNKNOWN)


if __name__ == "__main__":
    unittest.main()
