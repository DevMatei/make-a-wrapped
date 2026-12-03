"""Tests for skip/exclude artist, track and album filters."""

from __future__ import annotations

import unittest
from unittest import mock

from wrapped_fm import genres, routes
from wrapped_fm.app import create_app
from wrapped_fm.filters import build_exclude_set, normalise_filter_name


class FilterHelperTests(unittest.TestCase):
    def test_normalise_filter_name(self):
        self.assertEqual(normalise_filter_name("  RadioHEAD  "), "radiohead")
        self.assertEqual(normalise_filter_name("The   Beatles"), "the beatles")

    def test_build_exclude_set(self):
        self.assertEqual(build_exclude_set([" A ", "", "b"]), {"a", "b"})
        self.assertEqual(build_exclude_set(None), set())


class GenreExcludeTests(unittest.TestCase):
    def test_get_top_genre_skips_excluded_artists(self):
        artists = [
            {"artist_name": name, "artist_mbid": None}
            for name in ["Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta", "Eta"]
        ]
        with mock.patch.object(genres, "get_top_artists_payload", return_value=artists), \
                mock.patch.object(genres, "extract_artist_mbid", side_effect=lambda artist: artist["artist_name"].lower()), \
                mock.patch.object(genres, "lookup_artist_tag", side_effect=lambda mbid: f"tag-{mbid}") as lookup:
            genre = genres.get_top_genre("user", exclude=["Alpha", "Beta"])

        self.assertEqual(genre, "tag-gamma")
        looked_up = {call.args[0] for call in lookup.call_args_list}
        self.assertNotIn("alpha", looked_up)
        self.assertNotIn("beta", looked_up)


class StatsEndpointTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config.update(TESTING=True, RATELIMIT_ENABLED=False)
        self.client = self.app.test_client()

    def test_top_tracks_includes_track_artists_for_lastfm(self):
        entries = [("Song A", "Artist X"), ("Song B", "Artist Y")]
        with mock.patch.object(routes, "get_lastfm_top_track_entries", return_value=entries):
            response = self.client.get("/top/tracks/testuser/5?service=lastfm")

        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["tracks"], ["Song A", "Song B"])
        self.assertEqual(data["track_artists"], ["Artist X", "Artist Y"])

    def test_top_tracks_includes_track_artists_for_listenbrainz(self):
        payload = [
            {"track_name": "Song A", "artist_name": "Artist X"},
            {"track_name": "Song B"},
        ]
        with mock.patch.object(routes, "get_top_tracks_payload", return_value=payload):
            response = self.client.get("/top/tracks/testuser/5")

        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["tracks"], ["Song A", "Song B"])
        self.assertEqual(data["track_artists"], ["Artist X", ""])

    def test_genre_endpoint_passes_exclude(self):
        with mock.patch.object(routes, "get_top_genre", return_value="Rock") as get_genre:
            response = self.client.get("/top/genre/user/testuser?exclude=Alpha&exclude=Beta,Gamma")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(get_genre.call_args.kwargs.get("exclude"), ["Alpha", "Beta", "Gamma"])

    def test_maloja_stats_passes_count_and_exclude(self):
        with mock.patch.object(routes, "normalise_maloja_url", side_effect=lambda value: value), \
                mock.patch.object(routes, "fetch_maloja_stats", return_value={"artists": []}) as fetch_stats:
            response = self.client.get("/api/maloja/stats?server=https://maloja.example&count=15&exclude=Alpha")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(fetch_stats.call_args.kwargs.get("count"), 15)
        self.assertEqual(fetch_stats.call_args.kwargs.get("exclude"), ["Alpha"])
