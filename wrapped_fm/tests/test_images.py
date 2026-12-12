"""Tests for the cover art fetching and caching."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from wrapped_fm import images


class ImageCacheTestCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for patcher in (
            mock.patch.object(images, "ART_CACHE_DIR", Path(self.dir.name)),
            mock.patch.object(images, "image_bytes_cache", images.TTLCache(ttl=60, max_size=16)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_cover_art_survives_a_restart_on_disk(self):
        with mock.patch.object(images, "_download_cover_art_uncached", return_value=("image/jpeg", b"cover")) as download:
            self.assertEqual(images._download_cover_art("rel", "caa"), ("image/jpeg", b"cover"))
        images.image_bytes_cache.clear()
        with mock.patch.object(images, "_download_cover_art_uncached") as download:
            self.assertEqual(images._download_cover_art("other-rel", "caa"), ("image/jpeg", b"cover"))
            download.assert_not_called()

    def test_misses_are_not_written_to_disk(self):
        with mock.patch.object(images, "_download_cover_art_uncached", return_value=None):
            self.assertIsNone(images._download_cover_art("rel", None))
        self.assertEqual(list(Path(self.dir.name).iterdir()), [])

    def test_unwritable_cache_dir_still_returns_art(self):
        with mock.patch.object(images, "ART_CACHE_DIR", Path("/proc/no-such-dir")), \
                mock.patch.object(images, "_download_cover_art_uncached", return_value=("image/png", b"x")):
            self.assertEqual(images._download_cover_art("rel", None), ("image/png", b"x"))

    def test_first_cover_art_keeps_ranking_and_skips_duplicates(self):
        calls = []

        def download(release, caa):
            calls.append(caa or release)
            return ("image/jpeg", (caa or release).encode()) if (caa or release) in ("b", "c") else None

        with mock.patch.object(images, "_download_cover_art", side_effect=download):
            art = images._first_cover_art([("a", None), ("b", "b"), ("x", "b"), ("c", "c"), ("d", None)])
        self.assertEqual(art, ("image/jpeg", b"b"))
        self.assertEqual(sorted(calls), ["a", "b", "c"])

    def test_old_files_are_pruned_past_the_size_cap(self):
        with mock.patch.object(images, "ART_CACHE_MAX_BYTES", 25):
            for index in range(3):
                images._write_disk_art(("caa", str(index)), ("image/jpeg", b"12345678"))
            images._prune_disk_art()
        self.assertEqual(len(list(Path(self.dir.name).glob("*.art"))), 1)


class ArtistAliasTestCase(unittest.TestCase):
    def test_ye_is_looked_up_as_kanye_west(self):
        # by name last.fm turns "Ye" into Yes, and it has nothing under his mbid
        with mock.patch.object(images, "_resolve_provider", return_value=mock.Mock(api_key="key")), \
                mock.patch.object(images, "_lookup_lastfm_album_image", return_value=None) as lookup:
            images._download_lastfm_artist_image_uncached("Ye", "164f0d73-1234-4e2c-8743-d77bf2191051", "lastfm")
        lookup.assert_called_once_with("Kanye West", None, service="lastfm")


if __name__ == "__main__":
    unittest.main()
