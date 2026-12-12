"""Artist and cover artwork helpers."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import logging
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from werkzeug.exceptions import HTTPException

from .cache import TTLCache
from . import node_stats
from .config import (
    ART_CACHE_DIR,
    ART_CACHE_MAX_BYTES,
    ART_CACHE_TTL,
    COVER_ART_API,
    COVER_ART_LOOKUP_LIMIT,
    IMAGE_CACHE_MAX_BYTES,
    IMAGE_CACHE_TTL,
    IMAGE_CONCURRENCY,
    IMAGE_QUEUE_LIMIT,
    IMAGE_QUEUE_TIMEOUT,
)
from .date_range import DateRange
from .http import (
    cover_art_session,
    image_session,
    request_with_handling,
)
from .listenbrainz import (
    LB_COMPATIBLE_SERVICES,
    get_top_artists_payload,
    get_top_releases_payload,
    get_top_tracks_payload,
    normalise_count,
)
from .lastfm import (
    _needs_aggregation,
    _resolve_lastfm_period,
    _resolve_provider,
    get_lastfm_top_album_pairs,
    get_lastfm_top_artists,
)
from .musicbrainz import (
    extract_artist_mbid,
    extract_wikidata_qid,
    fetch_artist_details,
    lookup_wikidata_image,
    normalise_image_resource,
    search_artist_mbid,
)


logger = logging.getLogger("wrapped_fm")

SAFE_IMAGE_HOST_SUFFIXES = (
    "wikimedia.org",
    "last.fm",
    "libre.fm",
    "coverartarchive.org",
    "archive.org",
    "musicbrainz.org",
    "images-amazon.com",
)
SAFE_IMAGE_HOSTS = {"lastfm.freetls.fastly.net", "lastfm-img.freetls.fastly.net"}
MAX_IMAGE_REDIRECTS = 3
IMAGE_TIMEOUT = (5, 10)
HOST_CHECK_TTL = 300
# how many cover candidates to download at once, the first one with art wins
COVER_ART_BATCH = 3


class ImageQueueFullError(Exception):
    pass


class ImageQueueBusyError(Exception):
    pass


class ImageUnavailableError(Exception):
    pass


@dataclass
class ImageResult:
    content_type: str
    content: bytes
    queue_position: int


image_queue_lock = threading.Lock()
image_queue_size = 0
image_download_semaphore = threading.BoundedSemaphore(max(1, IMAGE_CONCURRENCY))


def _enter_image_queue() -> Optional[int]:
    global image_queue_size
    with image_queue_lock:
        if image_queue_size >= IMAGE_QUEUE_LIMIT:
            return None
        image_queue_size += 1
        return image_queue_size


def _leave_image_queue() -> None:
    global image_queue_size
    with image_queue_lock:
        image_queue_size = max(0, image_queue_size - 1)


def _is_safe_image_host(host: Optional[str]) -> bool:
    host = (host or "").lower()
    if host in SAFE_IMAGE_HOSTS:
        return True
    return any(host == suffix or host.endswith("." + suffix) for suffix in SAFE_IMAGE_HOST_SUFFIXES)


def _url_is_allowed(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme != "https":
        return False
    return _is_safe_image_host(parsed.hostname)


_host_checks: Dict[str, Tuple[float, bool]] = {}
_host_checks_lock = threading.Lock()


def _host_resolves_publicly(host: str) -> bool:
    # cover art hops through 2 or 3 hosts, no need to resolve each one on every image
    now = time.monotonic()
    with _host_checks_lock:
        cached = _host_checks.get(host)
    if cached and cached[0] > now:
        return cached[1]
    result = _resolve_publicly(host)
    with _host_checks_lock:
        if len(_host_checks) > 256:
            _host_checks.clear()
        _host_checks[host] = (now + HOST_CHECK_TTL, result)
    return result


def _resolve_publicly(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        return False
    if not infos:
        return False
    for info in infos:
        address = info[4][0]
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return False
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            return False
    return True


def _safe_image_fetch(session, url: str):
    if not _url_is_allowed(url):
        return None
    host = urlparse(url).hostname
    if not host or not _host_resolves_publicly(host):
        return None
    current_url = url
    for _ in range(MAX_IMAGE_REDIRECTS + 1):
        try:
            response = session.get(current_url, timeout=IMAGE_TIMEOUT, allow_redirects=False)
        except Exception as exc:
            logger.debug("image fetch failed: %s", exc)
            return None
        if response.status_code in (301, 302, 303, 307, 308):
            next_url = response.headers.get("Location")
            if not next_url or not _url_is_allowed(next_url):
                return None
            next_host = urlparse(next_url).hostname
            if not next_host or not _host_resolves_publicly(next_host):
                return None
            current_url = next_url
            continue
        return response
    return None


def _fetch_binary_image(url: str) -> Optional[Tuple[str, bytes]]:
    response = _safe_image_fetch(image_session, url)
    if response is None:
        return None
    if response.status_code == 404 or response.status_code >= 500:
        return None
    if not response.ok:
        return None
    content_type = response.headers.get("Content-Type", "")
    if "image" not in content_type.lower() or "svg" in content_type.lower():
        return None
    content = response.content
    if not content:
        return None
    return content_type, content


def _artist_image_candidates(artist_mbid: str) -> List[str]:
    try:
        details = fetch_artist_details(artist_mbid)
    except Exception as exc:
        logger.debug("MusicBrainz details failed for %s: %s", artist_mbid, exc)
        return []
    relations = details.get("relations") or []
    candidates: List[str] = []

    for relation in relations:
        if relation.get("type") != "image":
            continue
        resource = relation.get("url", {}).get("resource")
        candidate = normalise_image_resource(resource or "")
        if candidate and candidate not in candidates:
            candidates.append(candidate)

    if not candidates:
        qid = extract_wikidata_qid(relations)
        wikidata_candidate = lookup_wikidata_image(qid or "")
        if wikidata_candidate:
            candidates.append(wikidata_candidate)

    return candidates


def _art_size(value: Optional[Tuple[str, bytes]]) -> int:
    return len(value[1]) if value else 0


# one byte capped cache for downloaded art, shared by every source
image_bytes_cache = TTLCache(
    ttl=IMAGE_CACHE_TTL,
    max_size=512,
    max_bytes=IMAGE_CACHE_MAX_BYTES,
    sizeof=_art_size,
)


_art_writes = 0
_art_writes_lock = threading.Lock()


def _art_path(key: tuple) -> Path:
    return ART_CACHE_DIR / (hashlib.sha1(repr(key).encode("utf-8")).hexdigest() + ".art")


def _read_disk_art(key: tuple) -> Optional[Tuple[str, bytes]]:
    path = _art_path(key)
    try:
        if time.time() - path.stat().st_mtime > ART_CACHE_TTL:
            return None
        content_type, _, content = path.read_bytes().partition(b"\n")
    except OSError:
        return None
    if not content:
        return None
    return content_type.decode("ascii", errors="ignore"), content


def _prune_disk_art() -> None:
    entries = []
    now = time.time()
    for path in ART_CACHE_DIR.glob("*.art"):
        try:
            stat = path.stat()
        except OSError:
            continue
        if now - stat.st_mtime > ART_CACHE_TTL:
            path.unlink(missing_ok=True)
        else:
            entries.append((stat.st_mtime, stat.st_size, path))
    total = sum(size for _, size, _ in entries)
    for _, size, path in sorted(entries):
        if total <= ART_CACHE_MAX_BYTES:
            break
        path.unlink(missing_ok=True)
        total -= size


def _write_disk_art(key: tuple, art: Tuple[str, bytes]) -> None:
    global _art_writes
    path = _art_path(key)
    temp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        ART_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        temp.write_bytes(art[0].encode("ascii", errors="ignore") + b"\n" + art[1])
        temp.replace(path)
    except OSError:
        temp.unlink(missing_ok=True)
        return
    with _art_writes_lock:
        _art_writes += 1
        prune = _art_writes % 100 == 1
    if prune:
        try:
            _prune_disk_art()
        except OSError:
            logger.debug("art cache prune failed", exc_info=True)


def _cached_art(key: tuple, download: Callable[[], Optional[Tuple[str, bytes]]]) -> Optional[Tuple[str, bytes]]:
    # memory first, then disk, so covers survive restarts and the slow archive.org
    # download only happens once per album
    loaded = []

    def load():
        art = _read_disk_art(key)
        if art:
            loaded.append("art from disk")
            return art
        art = download()
        loaded.append("art downloaded" if art else "art missing")
        if art:
            _write_disk_art(key, art)
        return art

    art = image_bytes_cache.get_or_compute(key, load)
    node_stats.record_event(loaded[0] if loaded else "art from memory")
    return art


# last.fm turns these names into a different artist, or knows nothing under their mbid
LASTFM_ARTIST_ALIASES = {
    "ye": "Kanye West",
}


def _download_artist_image(artist_mbid: str) -> Optional[Tuple[str, bytes]]:
    return _cached_art(("mb", artist_mbid), lambda: _download_artist_image_uncached(artist_mbid))


def _download_artist_image_uncached(artist_mbid: str) -> Optional[Tuple[str, bytes]]:
    for candidate in _artist_image_candidates(artist_mbid):
        art = _fetch_binary_image(candidate)
        if art:
            return art
    return None


def _is_lastfm_placeholder(url: str) -> bool:
    lowered = url.lower()
    from .config import LASTFM_PLACEHOLDER_HASHES

    return any(placeholder in lowered for placeholder in LASTFM_PLACEHOLDER_HASHES)


def _select_lastfm_image(images: List[Dict]) -> Optional[str]:
    if not images:
        return None
    size_order = {"mega": 6, "extralarge": 5, "large": 4, "medium": 3, "small": 2}
    candidates: List[Tuple[int, str]] = []
    for image in images:
        url = image.get("#text", "")
        if not url or _is_lastfm_placeholder(url):
            continue
        size_rank = size_order.get(image.get("size", "").lower(), 0)
        candidates.append((size_rank, url))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _fetch_lastfm_payload(
    method: str,
    *,
    artist_name: Optional[str] = None,
    artist_mbid: Optional[str] = None,
    extra_params: Optional[Dict[str, str]] = None,
    service: Optional[str] = None,
) -> Dict:
    provider = _resolve_provider(service)
    if not provider.api_key:
        return {}
    params: Dict[str, str] = {
        "method": method,
        "api_key": provider.api_key,
        "format": "json",
        "autocorrect": "1",
    }
    if artist_name:
        params["artist"] = artist_name
    if artist_mbid:
        params["mbid"] = artist_mbid
    if extra_params:
        params.update(extra_params)
    try:
        response = request_with_handling(provider.session, provider.api, params=params)
    except Exception as exc:
        logger.debug("music service %s failed: %s", method, exc)
        return {}
    if response.status_code == 404 or not response.ok:
        return {}
    try:
        payload = response.json()
    except ValueError:
        return {}
    if isinstance(payload, dict) and payload.get("error"):
        return {}
    return payload


def _lookup_lastfm_album_image(artist_name: str, artist_mbid: Optional[str], service: Optional[str] = None) -> Optional[str]:
    payload = _fetch_lastfm_payload(
        "artist.gettopalbums",
        artist_name=artist_name,
        artist_mbid=artist_mbid,
        extra_params={"limit": "5"},
        service=service,
    )
    top_albums = (payload.get("topalbums") or {}).get("album") or []
    for album in top_albums:
        image_url = _select_lastfm_image(album.get("image") or [])
        if image_url:
            return image_url
    return None


def _is_lastfm_family(service: str) -> bool:
    return service in ("lastfm", "librefm")


def _download_lastfm_user_top_album_image(
    username: str,
    service: str,
    range_obj: Optional[DateRange] = None,
) -> Optional[Tuple[str, bytes]]:
    provider = _resolve_provider(service)
    if not provider or not provider.api_key or not username:
        return None
    if _needs_aggregation(range_obj):
        albums = []
        for artist, album in get_lastfm_top_album_pairs(username, 3, range_obj=range_obj, service=service):
            info = _fetch_lastfm_payload("album.getinfo", artist_name=artist, extra_params={"album": album}, service=service)
            if isinstance(info.get("album"), dict):
                albums.append(info["album"])
    else:
        payload = _fetch_lastfm_payload(
            "user.gettopalbums",
            extra_params={"user": username, "period": _resolve_lastfm_period(range_obj), "limit": "3"},
            service=service,
        )
        albums = (payload.get("topalbums") or {}).get("album") or []
    for album in albums:
        image_url = _select_lastfm_image(album.get("image") or [])
        if image_url:
            art = _fetch_binary_image(image_url)
            if art:
                return art
    return None


def _download_lastfm_artist_image(artist_name: str, artist_mbid: Optional[str], service: str = "lastfm") -> Optional[Tuple[str, bytes]]:
    return _cached_art(
        ("lastfm", service, artist_name, artist_mbid),
        lambda: _download_lastfm_artist_image_uncached(artist_name, artist_mbid, service),
    )


def _download_lastfm_artist_image_uncached(artist_name: str, artist_mbid: Optional[str], service: str) -> Optional[Tuple[str, bytes]]:
    provider = _resolve_provider(service)
    if not provider.api_key or not artist_name:
        return None

    alias = LASTFM_ARTIST_ALIASES.get(artist_name.strip().casefold())
    if alias:
        artist_name, artist_mbid = alias, None

    # last.fm's artist.getinfo only returns the placeholder star these days, so go
    # straight to the artist's top album cover
    image_url = _lookup_lastfm_album_image(artist_name, artist_mbid, service=service)
    if not image_url:
        return None

    art = _fetch_binary_image(image_url)
    if art:
        return art
    return None


def _try_lastfm_artist_image(artist_name: str, artist_mbid: Optional[str]):
    # False means last.fm is busy, so skip straight to the musicbrainz fallback
    try:
        return _download_lastfm_artist_image(artist_name, artist_mbid, service="lastfm")
    except HTTPException:
        return False


def _collect_artist_candidates(
    username: str,
    *,
    service: str = "listenbrainz",
    range_obj: Optional[DateRange] = None,
) -> List[Tuple[str, Optional[str]]]:
    if service in ("lastfm", "librefm"):
        # mbids are only needed by the MusicBrainz fallback; resolve them lazily there
        artists = get_lastfm_top_artists(username, COVER_ART_LOOKUP_LIMIT, range_obj=range_obj, service=service)
        return [(name, None) for name in artists]

    artists = get_top_artists_payload(username, COVER_ART_LOOKUP_LIMIT, range_obj=range_obj, service=service)
    if not artists and range_obj and range_obj.is_custom:
        from .date_range import resolve_preset
        fallback = resolve_preset("this_year")
        artists = get_top_artists_payload(username, COVER_ART_LOOKUP_LIMIT, range_obj=fallback, service=service)
    candidates: List[Tuple[str, Optional[str]]] = []
    for artist in artists:
        name = artist.get("artist_name") or artist.get("name")
        artist_mbid = extract_artist_mbid(artist)
        if name:
            candidates.append((name, artist_mbid))
    return candidates


def _collect_cover_candidates(
    username: str,
    *,
    service: str = "listenbrainz",
    range_obj: Optional[DateRange] = None,
) -> List[Tuple[str, Optional[str]]]:
    if service not in LB_COMPATIBLE_SERVICES:
        return []
    weighted_candidates: Dict[Tuple[str, Optional[str]], int] = {}

    def add_candidate(
        release_mbid: Optional[str],
        caa_release_mbid: Optional[str],
        listen_count: int,
    ) -> None:
        if not release_mbid:
            return
        key = (release_mbid, caa_release_mbid)
        weight = max(listen_count, 1)
        current = weighted_candidates.get(key, 0)
        if weight > current:
            weighted_candidates[key] = weight

    releases = get_top_releases_payload(username, COVER_ART_LOOKUP_LIMIT, range_obj=range_obj, service=service)
    if not releases and range_obj and range_obj.is_custom:
        from .date_range import resolve_preset
        fallback = resolve_preset("this_year")
        releases = get_top_releases_payload(username, COVER_ART_LOOKUP_LIMIT, range_obj=fallback, service=service)
    for release in releases:
        listen_count = normalise_count(release.get("listen_count", 0))
        add_candidate(release.get("caa_release_mbid"), release.get("caa_release_mbid"), listen_count)
        add_candidate(release.get("release_mbid"), release.get("caa_release_mbid"), listen_count)

    recordings = get_top_tracks_payload(username, COVER_ART_LOOKUP_LIMIT, range_obj=range_obj, service=service)
    for recording in recordings:
        listen_count = normalise_count(recording.get("listen_count", 0))
        add_candidate(recording.get("caa_release_mbid"), recording.get("caa_release_mbid"), listen_count)
        add_candidate(recording.get("release_mbid"), recording.get("caa_release_mbid"), listen_count)

    if not weighted_candidates:
        return []

    sorted_candidates = sorted(
        weighted_candidates.items(),
        key=lambda item: item[1],
        reverse=True,
    )
    trimmed = [pair for pair, _ in sorted_candidates[:COVER_ART_LOOKUP_LIMIT]]
    return trimmed


def _download_cover_art(release_mbid: str, caa_release_mbid: Optional[str]) -> Optional[Tuple[str, bytes]]:
    # keyed by the image that actually gets fetched, so the release and its caa release share it
    identifier = caa_release_mbid or release_mbid
    return _cached_art(("caa", identifier), lambda: _download_cover_art_uncached(release_mbid, caa_release_mbid))


def _download_cover_art_uncached(release_mbid: str, caa_release_mbid: Optional[str]) -> Optional[Tuple[str, bytes]]:
    if not release_mbid:
        return None

    release_identifier = caa_release_mbid or release_mbid
    # CAA only serves 250/500/1200 thumbnails. a 404 means the release has no front
    # cover at all, so the smaller sizes won't exist either
    endpoints = [
        f"{COVER_ART_API}/{release_identifier}/front-1200",
        f"{COVER_ART_API}/{release_identifier}/front-500",
    ]

    for url in endpoints:
        response = _safe_image_fetch(cover_art_session, url)
        if response is None:
            continue

        if response.status_code == 404:
            return None
        if response.status_code >= 500:
            continue
        if not response.ok:
            continue

        content_type = response.headers.get("Content-Type", "")
        if "image" not in content_type.lower() or "svg" in content_type.lower():
            continue
        content = response.content
        if not content:
            continue
        return content_type, content

    return None


_cover_executor = ThreadPoolExecutor(max_workers=max(1, IMAGE_CONCURRENCY) * COVER_ART_BATCH, thread_name_prefix="cover-art")


def _first_cover_art(candidates: List[Tuple[str, Optional[str]]]) -> Optional[Tuple[str, bytes]]:
    # a release and its caa release often point at the same image, only fetch it once
    unique: List[Tuple[str, Optional[str]]] = []
    seen = set()
    for release_mbid, caa_release_mbid in candidates:
        identifier = caa_release_mbid or release_mbid
        if identifier and identifier not in seen:
            seen.add(identifier)
            unique.append((release_mbid, caa_release_mbid))
    # archive.org takes a couple of seconds per image, so try a few at once and keep the
    # best ranked one that has art
    for start in range(0, len(unique), COVER_ART_BATCH):
        batch = unique[start:start + COVER_ART_BATCH]
        futures = [_cover_executor.submit(_download_cover_art, *pair) for pair in batch]
        for future in futures:
            try:
                art = future.result()
            except Exception as exc:
                logger.debug("cover art download failed: %s", exc)
                art = None
            if art:
                return art
    return None


def fetch_artist_image_by_names(artist_names: List[str]) -> ImageResult:
    names = [name.strip() for name in artist_names if name and name.strip()][:3]
    if not names:
        raise ImageUnavailableError
    queue_position = _enter_image_queue()
    if queue_position is None:
        raise ImageQueueFullError
    acquired = image_download_semaphore.acquire(timeout=IMAGE_QUEUE_TIMEOUT)
    if not acquired:
        _leave_image_queue()
        raise ImageQueueBusyError
    try:
        for name in names:
            art = _try_lastfm_artist_image(name, None)
            if art is False:
                break
            if art:
                return ImageResult(art[0] or "image/jpeg", art[1], max(queue_position - 1, 0))
        for name in names:
            artist_mbid = search_artist_mbid(name)
            art = _download_artist_image(artist_mbid) if artist_mbid else None
            if art:
                return ImageResult(art[0] or "image/jpeg", art[1], max(queue_position - 1, 0))
    finally:
        image_download_semaphore.release()
        _leave_image_queue()
    raise ImageUnavailableError


def fetch_top_artist_image(
    username: str,
    *,
    preferred_source: str = "artist",
    service: str = "listenbrainz",
    range_obj: Optional[DateRange] = None,
) -> ImageResult:
    queue_position = _enter_image_queue()
    if queue_position is None:
        raise ImageQueueFullError
    acquired = image_download_semaphore.acquire(timeout=IMAGE_QUEUE_TIMEOUT)
    if not acquired:
        _leave_image_queue()
        raise ImageQueueBusyError

    try:
        preference_order = ["release", "artist"] if preferred_source == "release" else ["artist", "release"]

        artist_candidates: List[Tuple[str, Optional[str]]] = []

        for source in preference_order:
            if source == "release" and service in LB_COMPATIBLE_SERVICES:
                art = _first_cover_art(_collect_cover_candidates(username, service=service, range_obj=range_obj))
                if art:
                    content_type, content = art
                    return ImageResult(content_type or "image/jpeg", content, max(queue_position - 1, 0))
            elif source == "release" and _is_lastfm_family(service):
                art = _download_lastfm_user_top_album_image(username, service, range_obj=range_obj)
                if art:
                    content_type, content = art
                    return ImageResult(content_type or "image/jpeg", content, max(queue_position - 1, 0))
            else:
                if not artist_candidates:
                    artist_candidates = _collect_artist_candidates(username, service=service, range_obj=range_obj)
                # artist art always comes from Last.fm first (best photo quality),
                # regardless of which scrobble service was actually selected
                for artist_name, artist_mbid in artist_candidates:
                    art = _try_lastfm_artist_image(artist_name, artist_mbid)
                    if art is False:
                        break
                    if art:
                        content_type, content = art
                        return ImageResult(content_type or "image/jpeg", content, max(queue_position - 1, 0))

                for artist_name, artist_mbid in artist_candidates:
                    artist_mbid = artist_mbid or search_artist_mbid(artist_name)
                    if not artist_mbid:
                        continue
                    art = _download_artist_image(artist_mbid)
                    if art:
                        content_type, content = art
                        return ImageResult(content_type or "image/jpeg", content, max(queue_position - 1, 0))
    finally:
        image_download_semaphore.release()
        _leave_image_queue()

    raise ImageUnavailableError
