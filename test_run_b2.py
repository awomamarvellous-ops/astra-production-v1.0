"""The one-tap runner for Pydroid 3, with stand-in replies."""
import tempfile
import unittest
from unittest import mock

import run_b2
from test_store import Bybit


class Runner(unittest.TestCase):
    def run_in_temp(self, get):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(run_b2, "HERE", folder):
            return run_b2.main(folder + "/data", get)

    def test_reports_success(self):
        report = self.run_in_temp(Bybit())
        self.assertIn("verify: OK", report)
        self.assertIn("second rebuild matches: True", report)
        self.assertIn("RESULT: finished", report)

    def test_reports_failure_instead_of_crashing(self):
        report = self.run_in_temp(lambda p: ("x", '{"retCode": 10001, "retMsg": "blocked"}'))
        self.assertIn("RESULT: FAILED", report)
        self.assertIn("blocked", report)


if __name__ == "__main__":
    unittest.main()
