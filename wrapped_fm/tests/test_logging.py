"""Usernames must never reach the logs."""

from __future__ import annotations

import io
import logging
import unittest

from wrapped_fm import config


class RedactTests(unittest.TestCase):
    def test_upstream_urls_lose_the_username(self):
        cases = {
            "404 Client Error: Not Found for url: https://sonosphere.fm/1/stats/user/alice/artists?range=year":
                "https://sonosphere.fm/1/stats/user/<user>/artists?range=year",
            "https://ws.audioscrobbler.com/2.0/?method=user.gettopartists&user=alice&api_key=abc123":
                "user=<redacted>&api_key=<redacted>",
            "https://music.example.com/rest/getTopSongs?u=alice&t=deadbeef&s=salt":
                "u=<redacted>&t=<redacted>&s=<redacted>",
            "https://jellyfin.example.com/Users/abc-123/Items":
                "/Users/<user>/Items",
        }
        for raw, expected in cases.items():
            cleaned = config.redact(raw)
            self.assertIn(expected, cleaned)
            self.assertNotIn("alice", cleaned)

    def test_log_records_and_tracebacks_are_redacted(self):
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.addFilter(config._RedactFilter())
        log = logging.getLogger("redact-test")
        log.addHandler(handler)
        self.addCleanup(log.removeHandler, handler)
        try:
            raise RuntimeError("Not Found for url: https://api.listenbrainz.org/1/user/alice/listens")
        except RuntimeError:
            log.exception("lookup failed for %s", "https://x.test/?user=alice")
        output = stream.getvalue()
        self.assertNotIn("alice", output)
        self.assertIn("/user/<user>/listens", output)


if __name__ == "__main__":
    unittest.main()
