"""Tests for the shared upstream pacer."""

from __future__ import annotations

import os
import time
import unittest

from wrapped_fm.http import _SharedRatePacer


class SharedRatePacerTests(unittest.TestCase):
    def test_burst_goes_out_at_once_then_falls_back_to_the_rate(self):
        pacer = _SharedRatePacer(f"test-{os.getpid()}-{time.time_ns()}", 0.05, burst=4)
        self.addCleanup(lambda: os.unlink(pacer._path))
        started = time.monotonic()
        stamps = []
        for _ in range(6):
            pacer.wait()
            stamps.append(time.monotonic() - started)
        self.assertLess(stamps[3], 0.03)
        self.assertGreaterEqual(stamps[4], 0.04)
        self.assertGreaterEqual(stamps[5], 0.09)


if __name__ == "__main__":
    unittest.main()
