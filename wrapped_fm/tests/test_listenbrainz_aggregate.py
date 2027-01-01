"""Tests for the ListenBrainz aggregation path used by custom date ranges."""

from __future__ import annotations

import datetime as _dt
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from wrapped_fm import date_range, listenbrainz


START = int(_dt.datetime(2025, 6, 1, tzinfo=_dt.timezone.utc).timestamp())
END = int(_dt.datetime(2025, 7, 1, tzinfo=_dt.timezone.utc).timestamp())
JUNE = date_range.DateRange(
    preset="specific_month", label="June 2025", kind="month", start_ts=START, end_ts=END,
    lb_range=None, lastfm_period=None, is_custom=True,
)


def _listen(artist, track, listened_at):
    return {
        "listened_at": listened_at,
        "track_metadata": {"artist_name": artist, "track_name": track, "release_name": None, "additional_info": {}},
    }


def _pages(*pages):
    responses = iter(pages)

    def fake_get(url, params=None, timeout=None):
        listens = next(responses, None)
        if listens is None:
            return SimpleNamespace(ok=True, status_code=204, json=lambda: {"payload": {"listens": []}})
        return SimpleNamespace(ok=True, status_code=200, json=lambda: {"payload": {"listens": listens}})

    return patch.object(listenbrainz.listenbrainz_aggregate_session, "get", side_effect=fake_get)


class ListenBrainzAggregationTests(unittest.TestCase):
    def setUp(self):
        listenbrainz.listenbrainz_cache.clear()
        listenbrainz.aggregation_cache.clear()

    def test_aggregate_listens_in_range_uses_pagination(self):
        span = END - START - 60
        timestamps = [START + (i * span) // 1500 for i in range(1500)]
        pages = [sorted(timestamps[-1000:], reverse=True), sorted(timestamps[:500], reverse=True)]

        with _pages(*[[_listen("Alpha", f"Track {ts}", ts) for ts in page] for page in pages]):
            aggregated = listenbrainz._aggregate_listens_in_range("testuser", JUNE)

        self.assertEqual(aggregated.total_listen_count, 1500)
        self.assertFalse(aggregated.reached_limit)
        self.assertEqual(aggregated.top_artists[0]["artist_name"], "Alpha")
        self.assertEqual(aggregated.top_artists[0]["listen_count"], 1500)

    def test_aggregate_payload_filters_window_and_limits_count(self):
        listens = [
            _listen("Alpha", "T1", START + 100),
            _listen("Alpha", "T2", START + 200),
            _listen("Before", "T3", START - 1000),
            _listen("After", "T4", END + 1000),
        ] + [_listen(f"Artist {i}", f"Track {i}", START + 300 + i) for i in range(10)]

        with _pages(listens):
            payload = listenbrainz._aggregate_payload_for_range("testuser", "artists", JUNE, count=5)

        names = [artist["artist_name"] for artist in payload["artists"]]
        self.assertEqual(len(names), 5)
        self.assertEqual((names[0], payload["artists"][0]["listen_count"]), ("Alpha", 2))
        self.assertNotIn("Before", names)
        self.assertNotIn("After", names)
        self.assertEqual(payload["_meta"]["total_listen_count"], 12)
        self.assertFalse(payload["_meta"]["reached_limit"])

    def test_aggregate_artists_merges_name_variants_with_same_mbid(self):
        listens = []
        for artist, mbid, count in (
            ("Artist Name", "artist-id", 2),
            ("ARTIST NAME", "artist-id", 3),
            ("Other Artist", "other-id", 1),
        ):
            for index in range(count):
                entry = _listen(artist, f"{artist} {index}", START + index)
                entry["track_metadata"]["additional_info"]["artist_mbids"] = [mbid]
                listens.append(entry)

        with _pages(listens):
            payload = listenbrainz._aggregate_payload_for_range("testuser", "artists", JUNE, count=5)

        self.assertEqual(payload["artists"], [
            {"artist_name": "ARTIST NAME", "artist_mbid": "artist-id", "listen_count": 5},
            {"artist_name": "Other Artist", "artist_mbid": "other-id", "listen_count": 1},
        ])


DAY = 86400
YEAR_START = int(_dt.datetime(2026, 1, 1, tzinfo=_dt.timezone.utc).timestamp())
YEAR_END = int(_dt.datetime(2027, 1, 1, tzinfo=_dt.timezone.utc).timestamp())
NOW = YEAR_START + 300 * DAY


def _activity(start, days, step, count, to_ts):
    # lb's buckets end one second before the next one starts
    items = [{"from_ts": start + i * step, "to_ts": start + (i + 1) * step - 1, "listen_count": count} for i in range(days)]
    return {"from_ts": start, "to_ts": to_ts, "listening_activity": items}


class ListeningActivityCoverageTests(unittest.TestCase):
    def count(self, payloads, walked=10):
        resolved = date_range.DateRange(
            preset="this_year", label="2026", kind="year", start_ts=YEAR_START, end_ts=YEAR_END,
            lb_range="this_year", lastfm_period=None, is_custom=False,
        )
        windows = []

        def aggregate(username, window, service):
            windows.append((window.start_ts, window.end_ts))
            return SimpleNamespace(total_listen_count=walked)

        with patch.object(listenbrainz, "_fetch_activity", side_effect=lambda u, r, s: payloads.get(r, {})), \
                patch.object(listenbrainz, "_aggregate_listens_in_range", side_effect=aggregate), \
                patch.object(listenbrainz.time, "time", return_value=NOW):
            return listenbrainz._count_listens_in_range("user", resolved, ("this_year",), "listenbrainz"), windows

    def test_stale_year_stats_are_filled_from_fresh_daily_stats(self):
        stale_until = YEAR_START + 200 * DAY
        fresh_from = YEAR_START + 240 * DAY
        payloads = {
            "this_year": _activity(YEAR_START, 10, 20 * DAY, 100, stale_until),
            "month": _activity(fresh_from, 58, DAY, 5, fresh_from + 58 * DAY),
            "this_month": _activity(fresh_from + 30 * DAY, 29, DAY, 5, fresh_from + 59 * DAY),
        }
        total, windows = self.count(payloads)
        self.assertEqual(windows, [(stale_until, fresh_from), (fresh_from + 59 * DAY, NOW + 1)])
        self.assertEqual(total, 10 * 100 + 59 * 5 + 2 * 10)

    def test_fresh_stats_are_skipped_when_the_year_is_up_to_date(self):
        payloads = {"this_year": _activity(YEAR_START, 300, DAY, 1, NOW - 600)}
        total, windows = self.count(payloads)
        self.assertEqual(windows, [])
        self.assertEqual(total, 300)

    def test_a_messy_map_walks_at_most_a_few_gaps(self):
        items = [{"from_ts": YEAR_START + i * 2 * DAY, "to_ts": YEAR_START + i * 2 * DAY + DAY - 1, "listen_count": 1} for i in range(150)]
        total, windows = self.count({"this_year": {"to_ts": NOW, "listening_activity": items}})
        self.assertEqual(len(windows), listenbrainz._MAX_GAPS)


class NewYearRolloverTests(unittest.TestCase):
    LAST_YEAR_START = int(_dt.datetime(2025, 1, 1, tzinfo=_dt.timezone.utc).timestamp())

    def artists(self, preset, payloads):
        resolved = date_range.resolve_preset(preset, reference=_dt.datetime(2027, 1, 1, 16, tzinfo=_dt.timezone.utc))

        def fetch(path, params=None, **kwargs):
            return payloads[params["range"]]

        walked = {"artists": [{"artist_name": "Walked"}]}
        with patch.object(listenbrainz, "fetch_listenbrainz", side_effect=fetch), \
                patch.object(listenbrainz, "_aggregate_payload_for_range", return_value=walked) as walk:
            items = listenbrainz.get_top_artists_payload("user", 5, range_obj=resolved)
        return items[0]["artist_name"], walk.called

    def payload(self, name, start):
        return {"artists": [{"artist_name": name}], "from_ts": start}

    def test_this_year_counts_listens_when_lb_still_serves_the_old_year(self):
        payloads = {"this_year": self.payload("Old", YEAR_START)}
        self.assertEqual(self.artists("this_year", payloads), ("Walked", True))

    def test_last_year_is_read_from_this_year_until_lb_rolls_over(self):
        payloads = {"year": self.payload("Older", self.LAST_YEAR_START), "this_year": self.payload("Right", YEAR_START)}
        self.assertEqual(self.artists("last_year", payloads), ("Right", False))

    def test_up_to_date_stats_are_used_as_they_are(self):
        self.assertEqual(self.artists("this_year", {"this_year": self.payload("Fresh", YEAR_END)}), ("Fresh", False))

    def test_stats_without_a_start_date_are_trusted(self):
        self.assertEqual(self.artists("this_year", {"this_year": {"artists": [{"artist_name": "Fresh"}]}}), ("Fresh", False))


if __name__ == "__main__":
    unittest.main()
