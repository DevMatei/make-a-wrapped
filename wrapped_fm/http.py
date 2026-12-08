"""HTTP client configuration and helpers."""

from __future__ import annotations

import fcntl
import os
import struct
import tempfile
import threading
import time
from typing import Dict, Optional

import requests
from flask import abort
from requests import Response as RequestsResponse
from requests.adapters import HTTPAdapter
from requests.exceptions import RequestException
from urllib3.util.retry import Retry

from . import node_stats

from .config import (
    HTTP_POOL_MAXSIZE,
    HTTP_TIMEOUT,
    LASTFM_API,
    LASTFM_BURST,
    LASTFM_MIN_INTERVAL,
    LASTFM_USER_AGENT,
    LIBREFM_MIN_INTERVAL,
    LIBREFM_USER_AGENT,
    LISTENBRAINZ_API,
    LISTENBRAINZ_TOKEN,
    LISTENBRAINZ_USER_AGENT,
    MUSICBRAINZ_API,
    MUSICBRAINZ_USER_AGENT,
    SONOSPHERE_MIN_INTERVAL,
    WIKIDATA_ENTITY_API,
)


class _RatePacer:
    """Serialises outbound requests for a session with a minimum interval."""

    def __init__(self, min_interval: float) -> None:
        self.min_interval = min_interval
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            delay = max(0.0, self._next - now)
            self._next = max(now, self._next) + self.min_interval
        if delay:
            time.sleep(delay)


class _SharedRatePacer:
    """Like _RatePacer but the slots are shared by every worker through a lock file.
    Callers that would wait longer than their budget are turned away instead of queuing.
    burst lets that many calls go out at once when it's been quiet, the long run rate
    stays one per min_interval."""

    def __init__(self, name: str, min_interval: float, burst: int = 1) -> None:
        self.min_interval = min_interval
        self.allowance = max(0, burst - 1) * min_interval
        self._path = os.path.join(tempfile.gettempdir(), f"make-a-wrapped-pace-{name}")
        self._fallback = _RatePacer(min_interval)

    def wait(self, budget: Optional[float] = None) -> None:
        if self.min_interval <= 0:
            return
        try:
            fd = os.open(self._path, os.O_CREAT | os.O_RDWR, 0o600)
        except OSError:
            self._fallback.wait()
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            raw = os.pread(fd, 8, 0)
            slot = struct.unpack("d", raw)[0] if len(raw) == 8 else 0.0
            now = time.time()
            delay = max(0.0, slot - now - self.allowance)
            if budget is not None and delay > budget:
                abort(503, description="The music service is busy right now. Try again in a minute.")
            os.pwrite(fd, struct.pack("d", max(now, slot) + self.min_interval), 0)
        finally:
            os.close(fd)
        if delay:
            time.sleep(delay)


def _pace(session: requests.Session, budget: Optional[float] = None) -> None:
    pacer = getattr(session, "_upstream_pacer", None)
    if isinstance(pacer, _SharedRatePacer):
        pacer.wait(budget)
    elif pacer is not None:
        pacer.wait()


def _retry_after_seconds(response: RequestsResponse, default: float = 5.0) -> float:
    value = response.headers.get("Retry-After", "").strip()
    try:
        return max(1.0, float(value))
    except (TypeError, ValueError):
        return default


def _configure_session(
    session: requests.Session,
    retries: int = 3,
    pool_maxsize: int = HTTP_POOL_MAXSIZE,
) -> None:
    retry = Retry(
        total=retries,
        read=retries,
        connect=retries,
        status=retries,
        backoff_factor=0.5,
        status_forcelist=(500, 502, 503, 504),
        allowed_methods=("GET", "HEAD"),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(
        max_retries=retry,
        pool_connections=pool_maxsize,
        pool_maxsize=pool_maxsize,
    )
    session.mount("http://", adapter)
    session.mount("https://", adapter)


def _configure_no_retry_session(
    session: requests.Session,
    pool_maxsize: int = HTTP_POOL_MAXSIZE,
) -> None:
    retry = Retry(total=0, raise_on_status=False)
    adapter = HTTPAdapter(
        max_retries=retry,
        pool_connections=pool_maxsize,
        pool_maxsize=pool_maxsize,
    )
    session.mount("http://", adapter)
    session.mount("https://", adapter)


listenbrainz_session = requests.Session()
listenbrainz_session.headers.update(
    {"User-Agent": LISTENBRAINZ_USER_AGENT, "Accept": "application/json"}
)
_configure_session(listenbrainz_session)

musicbrainz_session = requests.Session()
musicbrainz_session.headers.update(
    {"User-Agent": MUSICBRAINZ_USER_AGENT, "Accept": "application/json"}
)
_configure_session(musicbrainz_session)

cover_art_session = requests.Session()
cover_art_session.headers.update({"User-Agent": LISTENBRAINZ_USER_AGENT})
# art is optional, so a slow or failing image host gets skipped instead of retried
_configure_no_retry_session(cover_art_session)

wikidata_session = requests.Session()
wikidata_session.headers.update(
    {"User-Agent": LISTENBRAINZ_USER_AGENT, "Accept": "application/json"}
)
_configure_session(wikidata_session)

image_session = requests.Session()
image_session.headers.update(
    {
        "User-Agent": LISTENBRAINZ_USER_AGENT,
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }
)
# art is optional, so a slow or failing image host gets skipped instead of retried
_configure_no_retry_session(image_session)

lastfm_session = requests.Session()
lastfm_session.headers.update(
    {"User-Agent": LASTFM_USER_AGENT, "Accept": "application/json"}
)
_lastfm_pacer = _SharedRatePacer("lastfm", LASTFM_MIN_INTERVAL, LASTFM_BURST)
lastfm_session._upstream_pacer = _lastfm_pacer
_configure_session(lastfm_session)

listenbrainz_aggregate_session = requests.Session()
listenbrainz_aggregate_session.headers.update(
    {"User-Agent": LISTENBRAINZ_USER_AGENT, "Accept": "application/json"}
)
if LISTENBRAINZ_TOKEN:
    listenbrainz_aggregate_session.headers["Authorization"] = f"Token {LISTENBRAINZ_TOKEN}"
_configure_no_retry_session(listenbrainz_aggregate_session)

lastfm_aggregate_session = requests.Session()
lastfm_aggregate_session.headers.update(
    {"User-Agent": LASTFM_USER_AGENT, "Accept": "application/json"}
)
lastfm_aggregate_session._upstream_pacer = _lastfm_pacer
_configure_no_retry_session(lastfm_aggregate_session)

librefm_session = requests.Session()
librefm_session.headers.update(
    {"User-Agent": LIBREFM_USER_AGENT, "Accept": "application/json"}
)
librefm_session._upstream_pacer = _RatePacer(LIBREFM_MIN_INTERVAL)
_configure_session(librefm_session)

librefm_aggregate_session = requests.Session()
librefm_aggregate_session.headers.update(
    {"User-Agent": LIBREFM_USER_AGENT, "Accept": "application/json"}
)
librefm_aggregate_session._upstream_pacer = _RatePacer(LIBREFM_MIN_INTERVAL)
_configure_no_retry_session(librefm_aggregate_session)

sonosphere_session = requests.Session()
sonosphere_session.headers.update(
    {"User-Agent": LISTENBRAINZ_USER_AGENT, "Accept": "application/json"}
)
sonosphere_session._upstream_pacer = _RatePacer(SONOSPHERE_MIN_INTERVAL)
_configure_no_retry_session(sonosphere_session)

musicbrainz_aggregate_session = requests.Session()
musicbrainz_aggregate_session.headers.update(
    {"User-Agent": MUSICBRAINZ_USER_AGENT, "Accept": "application/json"}
)
_configure_no_retry_session(musicbrainz_aggregate_session)

deezer_session = requests.Session()
deezer_session.headers.update(
    {"User-Agent": LASTFM_USER_AGENT, "Accept": "application/json"}
)
_configure_session(deezer_session)


def request_with_handling(
    session: requests.Session,
    url: str,
    *,
    params: Optional[Dict[str, str]] = None,
    timeout: Optional[float] = None,
    allow_redirects: bool = True,
    pace_budget: Optional[float] = None,
) -> RequestsResponse:
    """Perform a GET request with shared retry and error handling."""
    _pace(session, pace_budget)
    last_exc: Optional[Exception] = None
    attempts = 0
    while True:
        try:
            response = session.get(
                url,
                params=params,
                timeout=timeout or HTTP_TIMEOUT,
                allow_redirects=allow_redirects,
            )
        except RequestException as exc:
            last_exc = exc
            node_stats.record_upstream(url, None, 0.0)
            if attempts >= 3:
                abort(502, description=f"Upstream request failed: {last_exc}")
            attempts += 1
            time.sleep(0.4 * attempts)
            _pace(session, pace_budget)
            continue
        if response.status_code == 429 and attempts < 5:
            attempts += 1
            time.sleep(_retry_after_seconds(response))
            _pace(session, pace_budget)
            continue
        if response.status_code in (500, 502, 503, 504) and attempts < 4:
            attempts += 1
            time.sleep(0.5 * attempts)
            _pace(session, pace_budget)
            continue
        return response


def _track_upstream(response: RequestsResponse, *args, **kwargs) -> None:
    node_stats.record_upstream(response.url, response.status_code, response.elapsed.total_seconds())


for _session in [value for value in list(globals().values()) if isinstance(value, requests.Session)]:
    _session.hooks["response"].append(_track_upstream)
