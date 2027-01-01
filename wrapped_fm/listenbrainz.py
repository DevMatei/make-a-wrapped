"""ListenBrainz statistics helpers."""

from __future__ import annotations

import logging
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import Dict, List, Optional, Tuple

from flask import abort

from .cache import TTLCache
from .config import (
    AVERAGE_TRACK_LENGTH_MINUTES,
    AVERAGE_TRACK_SAMPLE_LIMIT,
    LISTENBRAINZ_API,
    LISTENBRAINZ_CACHE_SIZE,
    LISTENBRAINZ_CACHE_TTL,
    LISTEN_RANGE,
    MAX_TOP_RESULTS,
    SONOSPHERE_API,
)
from .date_range import DateRange
from .http import listenbrainz_aggregate_session, request_with_handling, sonosphere_session
from .musicbrainz import lookup_recording_length


logger = logging.getLogger("wrapped_fm")


@dataclass(frozen=True)
class _Backend:
    api: str
    label: str
    session: object


# services that speak the ListenBrainz API
LB_BACKENDS = {
    "listenbrainz": _Backend(LISTENBRAINZ_API, "ListenBrainz", listenbrainz_aggregate_session),
    "sonosphere": _Backend(SONOSPHERE_API, "Sonosphere", sonosphere_session),
}
LB_COMPATIBLE_SERVICES = frozenset(LB_BACKENDS)


def _backend(service: Optional[str]) -> _Backend:
    return LB_BACKENDS.get(service or "listenbrainz", LB_BACKENDS["listenbrainz"])


listenbrainz_cache = TTLCache(ttl=LISTENBRAINZ_CACHE_TTL, max_size=LISTENBRAINZ_CACHE_SIZE)
# typos make every stats range ask upstream again, so remember missing users for a bit
_missing_users = TTLCache(ttl=300, max_size=5000)
_USER_IN_PATH = re.compile(r"/user/([^/]+)/")
aggregation_cache = TTLCache(ttl=300, max_size=256)

LISTEN_AGGREGATION_PAGE_SIZE = 1000  # API max
LISTEN_AGGREGATION_MAX_PAGES = 15
LISTEN_AGGREGATION_MAX_LISTENS = LISTEN_AGGREGATION_PAGE_SIZE * LISTEN_AGGREGATION_MAX_PAGES
LISTEN_AGGREGATION_TIMEOUT = 30  # the endpoint can take >15s for heavy users
LISTEN_AGGREGATION_BUDGET = 60


@dataclass
class _AggregatedListens:
    top_artists: List[Dict[str, object]] = field(default_factory=list)
    top_tracks: List[Dict[str, object]] = field(default_factory=list)
    top_releases: List[Dict[str, object]] = field(default_factory=list)
    total_listen_count: int = 0
    reached_limit: bool = False
    failed: bool = False


def user_missing(username: str, service: str) -> bool:
    return bool(_missing_users.get((_backend(service).api, username.lower())))


def fetch_listenbrainz(
    path: str,
    params: Optional[Dict[str, str]] = None,
    *,
    timeout: Optional[float] = None,
    service: str = "listenbrainz",
) -> Dict:
    backend = _backend(service)
    user = _USER_IN_PATH.search(path)
    missing_key = (backend.api, user.group(1).lower()) if user else None
    if missing_key and _missing_users.get(missing_key):
        abort(404, description=f"{backend.label} user not found")
    param_items: Tuple[Tuple[str, str], ...] = tuple(sorted((params or {}).items()))
    cache_key = (backend.api, path, param_items)
    return listenbrainz_cache.get_or_compute(
        cache_key, lambda: _fetch_listenbrainz_uncached(backend, path, params, timeout, missing_key)
    )


def _fetch_listenbrainz_uncached(
    backend: _Backend,
    path: str,
    params: Optional[Dict[str, str]],
    timeout: Optional[float],
    missing_key: Optional[Tuple[str, str]] = None,
) -> Dict:
    label = backend.label
    url = f"{backend.api}{path}"
    response = request_with_handling(backend.session, url, params=params, timeout=timeout or 5)

    if response.status_code == 404:
        if missing_key and b"cannot find user" in response.content.lower():
            _missing_users.set(missing_key, True)
        abort(404, description=f"{label} user not found")
    if response.status_code >= 500:
        abort(503, description=f"{label} service unavailable")
    if not response.ok:
        abort(response.status_code, description=f"{label} request failed")

    content = response.content
    if not content.strip():
        return {}

    def _snippet() -> str:
        text = content.decode("utf-8", "replace").strip()
        return text[:200] + ("..." if len(text) > 200 else "")

    content_type = response.headers.get("Content-Type", "")
    if "application/json" not in content_type:
        logger.warning(
            "%s non-json response status=%s type=%s body=%s",
            label,
            response.status_code,
            content_type,
            _snippet() or "empty",
        )
        abort(502, description=f"Unexpected response from {label}")

    try:
        data = response.json()
    except ValueError:
        logger.warning(
            "%s undecodable response status=%s body=%s",
            label,
            response.status_code,
            _snippet() or "empty",
        )
        abort(502, description=f"Unable to decode {label} response")

    payload = data.get("payload") if isinstance(data, dict) else None
    if payload is None:
        abort(502, description=f"Missing payload in {label} response")
    return payload


def normalise_count(value: int) -> int:
    return max(int(value), 0)


def clamp_top_number(requested: int) -> int:
    return max(1, min(int(requested), MAX_TOP_RESULTS))


def _default_range() -> DateRange:
    from .date_range import resolve_preset, PRESET_THIS_YEAR

    try:
        return resolve_preset(LISTEN_RANGE)
    except ValueError:
        return resolve_preset(PRESET_THIS_YEAR)


# right after new year (or a new month) lb still serves the old period under the new name,
# so last year's stats can be sitting under "this_year"
_ROLLOVER_RANGES = {"year": "this_year", "month": "this_month"}


def _covers_period(payload: Dict, resolved: DateRange) -> bool:
    start = payload.get("from_ts")
    return not isinstance(start, int) or abs(start - resolved.start_ts) < _DAY


def _fetch_stat_payload(
    username: str,
    endpoint: str,
    key: str,
    *,
    range_obj: Optional[DateRange] = None,
    count: Optional[int] = None,
    service: str = "listenbrainz",
    allow_stale: bool = False,
) -> Dict:
    resolved = range_obj or _default_range()
    if not resolved.lb_range:
        return _aggregate_payload_for_range(username, endpoint, resolved, count=count, service=service)

    ranges = [resolved.lb_range]
    if resolved.lb_range != "all_time":
        ranges.append("all_time")
    check_period = not allow_stale and resolved.lb_range != "all_time"

    last_payload: Dict = {}
    for stat_range in ranges:
        params: Dict[str, str] = {"range": stat_range}
        if count is not None:
            params["count"] = str(count)
        try:
            payload = fetch_listenbrainz(f"/stats/user/{username}/{endpoint}", params, service=service)
        except Exception as exc:
            if user_missing(username, service):
                # let the 404 through so the site says "check the username / service"
                raise
            logger.warning("LB stats fetch failed for %s: %s", stat_range, exc)
            return {}
        if check_period and stat_range != "all_time" and not _covers_period(payload, resolved):
            payload = _replace_stale_payload(username, endpoint, resolved, params, count=count, service=service)
        last_payload = payload
        if payload.get(key):
            return payload
    return last_payload


def _replace_stale_payload(
    username: str, endpoint: str, resolved: DateRange, params: Dict[str, str], *, count: Optional[int], service: str
) -> Dict:
    rollover = _ROLLOVER_RANGES.get(resolved.lb_range)
    if rollover:
        try:
            payload = fetch_listenbrainz(
                f"/stats/user/{username}/{endpoint}", {**params, "range": rollover}, service=service
            )
            if isinstance(payload.get("from_ts"), int) and _covers_period(payload, resolved):
                return payload
        except Exception as exc:
            logger.warning("LB stats fetch failed for %s: %s", rollover, exc)
    return _aggregate_payload_for_range(username, endpoint, resolved, count=count, service=service)


def get_top_artists_payload(
    username: str, count: int, *, range_obj: Optional[DateRange] = None, service: str = "listenbrainz"
) -> List[Dict]:
    payload = _fetch_stat_payload(username, "artists", "artists", count=count, range_obj=range_obj, service=service)
    return payload.get("artists", [])


def get_top_tracks_payload(
    username: str, count: int, *, range_obj: Optional[DateRange] = None, service: str = "listenbrainz"
) -> List[Dict]:
    payload = _fetch_stat_payload(username, "recordings", "recordings", count=count, range_obj=range_obj, service=service)
    return payload.get("recordings", [])


def get_top_releases_payload(
    username: str, count: int, *, range_obj: Optional[DateRange] = None, service: str = "listenbrainz"
) -> List[Dict]:
    payload = _fetch_stat_payload(username, "releases", "releases", count=count, range_obj=range_obj, service=service)
    return payload.get("releases", [])


def format_ranked_lines(items) -> str:
    return "<br>".join(f"{idx + 1}. {value}" for idx, value in enumerate(items))


def calculate_average_track_minutes(username: str, service: str = "listenbrainz") -> Optional[float]:
    sample_limit = max(1, min(AVERAGE_TRACK_SAMPLE_LIMIT, 20))
    # only an average length, so an older period is fine here
    recordings = _fetch_stat_payload(
        username, "recordings", "recordings", count=sample_limit, service=service, allow_stale=True
    ).get("recordings", [])

    unique_mbids: List[str] = []
    for recording in recordings:
        recording_mbid = recording.get("recording_mbid")
        if recording_mbid and recording_mbid not in unique_mbids:
            unique_mbids.append(recording_mbid)
        if len(unique_mbids) >= 6:
            break

    length_map: Dict[str, int] = {}
    if unique_mbids:
        def _lookup(mbid: str) -> Tuple[str, Optional[int]]:
            try:
                return mbid, lookup_recording_length(mbid)
            except Exception:
                return mbid, None
        with ThreadPoolExecutor(max_workers=3) as pool:
            for mbid, length in pool.map(_lookup, unique_mbids):
                if length:
                    length_map[mbid] = length

    total_length_ms = 0
    total_listens = 0
    for recording in recordings:
        recording_mbid = recording.get("recording_mbid")
        listen_count = normalise_count(recording.get("listen_count", 0))
        if listen_count <= 0:
            continue
        length_ms = length_map.get(recording_mbid) if recording_mbid else None
        if not length_ms:
            continue
        total_length_ms += length_ms * listen_count
        total_listens += listen_count

    if total_listens <= 0:
        return None
    return (total_length_ms / total_listens) / 60000.0


_ACTIVITY_RANGES = ("this_year", "year", "all_time")
# lb recomputes these daily, while this_year/year can lag weeks behind
_FRESH_ACTIVITY_RANGES = ("month", "this_month")
_DAY = 86400
# tiny holes between buckets aren't worth a request, and a messy coverage map shouldn't
# turn into a pile of listen walks
_MIN_GAP = 3600
_MAX_GAPS = 3


def _fetch_activity(username: str, lb_range: str, service: str) -> Dict:
    try:
        return fetch_listenbrainz(
            f"/stats/user/{username}/listening-activity",
            {"range": lb_range},
            service=service,
        ) or {}
    except Exception as exc:
        if user_missing(username, service):
            raise
        logger.debug("%s listening-activity %s failed: %s", service, lb_range, exc)
        return {}


def _fetch_activities(username: str, ranges, service: str) -> List[Dict]:
    with ThreadPoolExecutor(max_workers=len(ranges)) as pool:
        return list(pool.map(lambda lb_range: _fetch_activity(username, lb_range, service), ranges))


def _covered_until(payload: Dict) -> int:
    to_ts = payload.get("to_ts") if isinstance(payload, dict) else None
    return to_ts if isinstance(to_ts, int) else 0


def _add_coverage(buckets: List[Tuple[int, int, int]], payload: Dict) -> None:
    # buckets from different ranges overlap (monthly vs daily), so a bucket is only taken
    # when nothing already counted overlaps it. a bucket's to_ts is its last second, and
    # counts are complete up to the payload's to_ts
    cap = _covered_until(payload)
    for item in payload.get("listening_activity") or []:
        start = item.get("from_ts")
        end = item.get("to_ts")
        if not isinstance(start, int) or not isinstance(end, int):
            continue
        end += 1
        if cap:
            end = min(end, cap)
        if end <= start:
            continue
        if any(start < other_end and other_start < end for other_start, other_end, _ in buckets):
            continue
        buckets.append((start, end, normalise_count(item.get("listen_count", 0))))


def _uncovered(buckets: List[Tuple[int, int, int]], start: int, end: int) -> List[Tuple[int, int]]:
    gaps = []
    cursor = start
    for bucket_start, bucket_end, _ in sorted(buckets):
        if bucket_end <= cursor:
            continue
        if bucket_start >= end:
            break
        if bucket_start > cursor:
            gaps.append((cursor, bucket_start))
        cursor = max(cursor, bucket_end)
    if cursor < end:
        gaps.append((cursor, end))
    gaps = [gap for gap in gaps if gap[1] - gap[0] >= _MIN_GAP]
    return sorted(sorted(gaps, key=lambda gap: gap[1] - gap[0], reverse=True)[:_MAX_GAPS])


def _count_listens_from_activity(buckets: List[Tuple[int, int, int]], start_ts: int, end_ts: int) -> int:
    return sum(count for bucket_start, bucket_end, count in buckets if bucket_end > start_ts and bucket_start < end_ts)


def _count_listens_in_range(username: str, resolved: DateRange, ranges, service: str) -> int:
    end = min(resolved.end_ts, int(time.time()) + 1)
    buckets: List[Tuple[int, int, int]] = []
    payloads = _fetch_activities(username, ranges, service)
    for payload in payloads:
        _add_coverage(buckets, payload)
    if not buckets and not any(payloads):
        return _aggregate_listens_in_range(username, resolved, service).total_listen_count

    gaps = _uncovered(buckets, resolved.start_ts, end)
    if sum(gap_end - gap_start for gap_start, gap_end in gaps) > _DAY:
        for payload in _fetch_activities(username, _FRESH_ACTIVITY_RANGES, service):
            _add_coverage(buckets, payload)
        gaps = _uncovered(buckets, resolved.start_ts, end)

    total = _count_listens_from_activity(buckets, resolved.start_ts, end)
    if gaps:
        # whatever the stats don't cover yet gets counted from the raw listens
        windows = [replace(resolved, start_ts=gap_start, end_ts=gap_end) for gap_start, gap_end in gaps]
        with ThreadPoolExecutor(max_workers=min(3, len(windows))) as pool:
            total += sum(pool.map(lambda window: _aggregate_listens_in_range(username, window, service).total_listen_count, windows))
    return total


def estimate_total_listen_minutes(
    username: str, *, range_obj: Optional[DateRange] = None, service: str = "listenbrainz"
) -> str:
    resolved = range_obj or _default_range()

    avg_pool = ThreadPoolExecutor(max_workers=1)
    avg_future = avg_pool.submit(calculate_average_track_minutes, username, service)
    avg_pool.shutdown(wait=False)

    ranges = (resolved.lb_range,) if resolved.lb_range else _ACTIVITY_RANGES
    total_listens = _count_listens_in_range(username, resolved, ranges, service)

    if total_listens <= 0:
        return "0"

    avg_minutes = avg_future.result() or AVERAGE_TRACK_LENGTH_MINUTES
    total_minutes = int(total_listens * avg_minutes)
    return f"{total_minutes:,}"


def _aggregate_payload_for_range(
    username: str,
    endpoint: str,
    range_obj: DateRange,
    *,
    count: Optional[int] = None,
    service: str = "listenbrainz",
) -> Dict:
    aggregated = _aggregate_listens_in_range(username, range_obj, service)
    attr_by_endpoint = {
        "artists": ("artists", "top_artists"),
        "recordings": ("recordings", "top_tracks"),
        "releases": ("releases", "top_releases"),
    }
    mapping = attr_by_endpoint.get(endpoint)
    if mapping is None:
        return {}
    list_key, attr_name = mapping
    items = getattr(aggregated, attr_name)
    if count is not None:
        items = items[:count]
    return {
        list_key: items,
        "range": range_obj.lb_range or range_obj.preset,
        "from_ts": range_obj.start_ts,
        "to_ts": range_obj.end_ts,
        "_meta": {
            "is_aggregated": True,
            "total_listen_count": aggregated.total_listen_count,
            "reached_limit": aggregated.reached_limit,
            "failed": aggregated.failed,
        },
    }


def _aggregation_cache_key(username: str, range_obj: DateRange, service: str) -> Tuple[str, str, str, int, int]:
    start = range_obj.start_ts - (range_obj.start_ts % 3600)
    end = range_obj.end_ts - (range_obj.end_ts % 3600)
    return (service, username, range_obj.preset, start, end)


def _aggregate_listens_in_range(
    username: str, range_obj: DateRange, service: str = "listenbrainz"
) -> _AggregatedListens:
    cache_key = _aggregation_cache_key(username, range_obj, service)
    return aggregation_cache.get_or_compute(
        cache_key, lambda: _aggregate_listens_uncached(username, range_obj, service)
    )


def _fetch_listens_page(username: str, max_ts: int, service: str = "listenbrainz") -> List[Dict]:
    backend = _backend(service)
    try:
        response = backend.session.get(
            f"{backend.api}/user/{username}/listens",
            params={"max_ts": str(max_ts), "count": str(LISTEN_AGGREGATION_PAGE_SIZE)},
            timeout=LISTEN_AGGREGATION_TIMEOUT,
        )
        if response.status_code == 404:
            return []
        if not response.ok:
            logger.debug("%s listens page %s returned %s", service, max_ts, response.status_code)
            return []
        data = response.json()
    except Exception as exc:
        logger.debug("%s listens page fetch failed: %s", service, exc)
        return []
    payload = data.get("payload") if isinstance(data, dict) else None
    if not isinstance(payload, dict):
        return []
    listens = payload.get("listens") or []
    return listens if isinstance(listens, list) else []


def _aggregate_listens_uncached(username: str, range_obj: DateRange, service: str = "listenbrainz") -> _AggregatedListens:
    result = _AggregatedListens()
    artist_counter: Counter = Counter()
    track_counter: Counter = Counter()
    release_counter: Counter = Counter()
    listened_at_min = range_obj.start_ts
    listened_at_max = range_obj.end_ts - 1

    def parse_listens(listens: List[Dict], upper_ts: int) -> Tuple[int, int]:
        # page_oldest tracks out-of-range listens too so paging keeps moving
        page_oldest = upper_ts
        count = 0
        for entry in listens:
            listened_at = entry.get("listened_at")
            if not isinstance(listened_at, int):
                continue
            page_oldest = min(page_oldest, listened_at)
            if listened_at < listened_at_min or listened_at > listened_at_max:
                continue
            track_metadata = entry.get("track_metadata") or {}
            artist_name = (track_metadata.get("artist_name") or "").strip()
            track_name = (track_metadata.get("track_name") or "").strip()
            release_name = (track_metadata.get("release_name") or "").strip()
            additional = track_metadata.get("additional_info") or {}
            recording_mbid = additional.get("recording_mbid") or None
            release_mbid = additional.get("release_mbid") or None
            artist_mbid = additional.get("artist_mbids")
            if isinstance(artist_mbid, list) and artist_mbid:
                artist_mbid = artist_mbid[0]
            elif not isinstance(artist_mbid, str):
                artist_mbid = None

            if artist_name:
                artist_counter[(artist_name, artist_mbid)] += 1
            if track_name:
                track_counter[(track_name, artist_name, release_name, recording_mbid)] += 1
            if release_name:
                release_counter[(release_name, artist_name, release_mbid)] += 1
            count += 1
        return count, page_oldest

    # the endpoint only pages by max_ts, so the walk is sequential
    next_max_ts = listened_at_max
    try:
        deadline = time.monotonic() + LISTEN_AGGREGATION_BUDGET
        for _ in range(LISTEN_AGGREGATION_MAX_PAGES):
            if time.monotonic() >= deadline:
                break
            listens = _fetch_listens_page(username, next_max_ts, service)
            if not listens:
                break
            count, page_oldest = parse_listens(listens, next_max_ts)
            result.total_listen_count += count
            if result.total_listen_count >= LISTEN_AGGREGATION_MAX_LISTENS:
                result.reached_limit = True
                break
            if len(listens) < LISTEN_AGGREGATION_PAGE_SIZE:
                break
            next_ts = page_oldest - 1
            if next_ts >= next_max_ts or next_ts < listened_at_min:
                break
            next_max_ts = next_ts
    except Exception as exc:
        logger.warning("%s aggregation failed: %s", service, exc)
        result.failed = True

    result.top_artists = _format_top_artists(artist_counter, MAX_TOP_RESULTS)
    result.top_tracks = _format_top_tracks(track_counter, MAX_TOP_RESULTS)
    result.top_releases = _format_top_releases(release_counter, MAX_TOP_RESULTS)
    return result


def _format_top_artists(counter: Counter, limit: int) -> List[Dict[str, object]]:
    grouped: Dict[Tuple[str, Optional[str]], Dict[str, object]] = {}
    # some listens of an artist come without an mbid, fold those into the mbid entry with the same name
    mbid_by_name = {" ".join(name.casefold().split()): mbid for (name, mbid) in counter if mbid}
    for (name, mbid), count in counter.items():
        folded = " ".join(name.casefold().split())
        mbid = mbid or mbid_by_name.get(folded)
        key = ("mbid", mbid) if mbid else ("name", folded)
        entry = grouped.setdefault(key, {"artist_name": name, "artist_mbid": mbid or None, "listen_count": 0})
        entry["listen_count"] = int(entry["listen_count"]) + count
        if count > entry.get("display_count", 0):
            entry["artist_name"] = name
            entry["display_count"] = count
    results = sorted(grouped.values(), key=lambda entry: int(entry["listen_count"]), reverse=True)
    return [
        {key: value for key, value in entry.items() if key != "display_count"}
        for entry in results[:limit]
    ]


def _format_top_tracks(counter: Counter, limit: int) -> List[Dict[str, object]]:
    return [
        {
            "track_name": track_name,
            "artist_name": artist_name,
            "release_name": release_name or "",
            "recording_mbid": recording_mbid,
            "release_mbid": None,
            "listen_count": count,
        }
        for (track_name, artist_name, release_name, recording_mbid), count in counter.most_common(limit)
    ]


def _format_top_releases(counter: Counter, limit: int) -> List[Dict[str, object]]:
    grouped: Dict[Tuple[str, str], Dict[str, object]] = {}
    # the same album shows up under several release mbids (editions, missing mbids), so group by name
    for (release_name, artist_name, release_mbid), count in counter.items():
        key = (" ".join(release_name.casefold().split()), " ".join(artist_name.casefold().split()))
        entry = grouped.setdefault(key, {"release_name": release_name, "artist_name": artist_name, "release_mbid": None, "listen_count": 0, "display_count": 0})
        entry["listen_count"] = int(entry["listen_count"]) + count
        if count > entry["display_count"]:
            entry.update(release_name=release_name, artist_name=artist_name, release_mbid=release_mbid, display_count=count)
    results = sorted(grouped.values(), key=lambda entry: int(entry["listen_count"]), reverse=True)
    return [
        {key: value for key, value in entry.items() if key != "display_count"}
        for entry in results[:limit]
    ]
