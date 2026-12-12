"""Versioned API for server-rendered Wrapped posters."""

from __future__ import annotations

import base64
import contextvars
import copy
import fcntl
import hashlib
import json
import logging
import os
import re
import resource
import shutil
import struct
import subprocess
import sys
import time
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from flask import Blueprint, Response, abort, current_app, jsonify, request
from werkzeug.exceptions import HTTPException

from . import catalog
from .cache import TTLCache
from . import node_stats
from . import renderer
from . import templates as template_store
from .config import (
    API_STATS_CLIENTS,
    API_RENDER_CONCURRENCY,
    API_RENDER_QUEUE_LIMIT,
    API_RENDER_QUEUE_TIMEOUT,
    CATALOG_RATE_LIMIT,
    IMAGE_RATE_LIMIT,
    PREVIEW_RATE_LIMIT,
    SITE_URL,
    TEMPLATE_ASSET_DIR,
    TEMPLATE_ASSET_MAX_BYTES,
    TEMPLATE_PREVIEW_DIR,
)
from .date_range import resolve_preset
from .genres import get_top_genre
from .lastfm import (
    estimate_lastfm_listen_minutes,
    get_lastfm_top_albums,
    get_lastfm_top_artists,
    get_lastfm_top_genre,
    get_lastfm_top_tracks,
)
from .listenbrainz import (
    LB_COMPATIBLE_SERVICES,
    clamp_top_number,
    estimate_total_listen_minutes,
    get_top_artists_payload,
    get_top_releases_payload,
    get_top_tracks_payload,
)
from .images import (
    ImageQueueBusyError,
    ImageQueueFullError,
    ImageUnavailableError,
    fetch_top_artist_image,
)
from .rate_limiter import rate_limit
from .metrics import record_generation

logger = logging.getLogger("wrapped_fm.api")
bp = Blueprint("wrapped_api_v1", __name__, url_prefix="/api/v1")

MAX_API_REQUEST_BYTES = 64 * 1024
MAX_CUSTOM_ARTWORK_BYTES = 32 * 1024
MAX_MULTIPART_REQUEST_BYTES = 12 * 1024 * 1024
MAX_UPLOADED_ARTWORK_BYTES = 10 * 1024 * 1024
MAX_SANITIZED_ARTWORK_BYTES = 8 * 1024 * 1024
MAX_PROVIDER_ARTWORK_BYTES = 6 * 1024 * 1024
MAX_SOURCE_IMAGE_PIXELS = 16_000_000
MAX_CANVAS_PIXELS = 2_500_000
MAX_RANKED_ITEMS = 10
DEFAULT_PROVIDER_ITEM_COUNT = 5
MAX_TEXT_LENGTH = 120
PROVIDER_SERVICES = {"listenbrainz", "sonosphere", "lastfm", "librefm"}
CUSTOM_FIELDS = {"artists", "tracks", "albums", "minutes", "genre", "period", "artwork"}
PREVIEW_DATA = {
    "artists": ["Phoebe Bridgers", "Tame Impala", "Radiohead", "Fleetwood Mac", "Kendrick Lamar"],
    "tracks": ["Motion Sickness", "The Less I Know the Better", "Weird Fishes", "Dreams", "Money Trees"],
    "albums": ["Punisher", "Currents", "OK Computer", "Rumours", "DAMN."],
    "minutes": "48,213",
    "genre": "Indie Rock",
    "period": {"label": "Sample"},
}
_render_slots = threading.BoundedSemaphore(API_RENDER_CONCURRENCY)
_render_pool = renderer.RenderPool(API_RENDER_CONCURRENCY)
_render_waiters = threading.BoundedSemaphore(API_RENDER_QUEUE_LIMIT)
_preview_locks: dict[str, threading.Lock] = {}
_preview_locks_guard = threading.Lock()


def _acquire_render_slot() -> bool:
    if _render_slots.acquire(blocking=False):
        return True
    if not _render_waiters.acquire(blocking=False):
        return False
    try:
        return _render_slots.acquire(timeout=API_RENDER_QUEUE_TIMEOUT)
    finally:
        _render_waiters.release()


@bp.errorhandler(HTTPException)
def handle_http_error(error: HTTPException):
    return api_http_error_response(error)


SPEC_PATH = "/api/v1/openapi.json"

# (status, words in the message, what to do about it). first match wins
ERROR_HINTS = (
    (400, "either data or source", 'send "source" to pull stats from a music service, or "data" with your own artists and tracks. not both.'),
    (400, "browser-only", 'read the stats from that server in your app, then send them as "data".'),
    (400, "provider must be", 'use "listenbrainz", "lastfm", "librefm" or "sonosphere".'),
    (400, "range", 'range.preset is one of this_year, last_year, last_12_months, last_6_months, this_month, last_month, all_time, '
                   'specific_month (with month and year), specific_year (with year) or custom (with start and end as YYYY-MM-DD).'),
    (400, "unsupported", f"remove the fields named in the message. every allowed field is in {SPEC_PATH}."),
    (400, "template must be", 'use a slug from GET /api/v1/templates, like "black".'),
    (400, "multipart", 'send two parts: "payload" with the JSON body and "artwork" with the image file.'),
    (400, "json", "check the body is valid JSON and a single object."),
    (400, "image", "send a PNG, JPEG or WebP. as a data url in JSON, or as the artwork file in multipart."),
    (400, "", f"check the request against {SPEC_PATH}."),
    (404, "template", 'list the real slugs with GET /api/v1/templates. "black" always exists.'),
    (404, "", f"the endpoints are POST /api/v1/wrapped and the /api/v1/templates routes. see {SPEC_PATH}."),
    (405, "", f"check the method. see {SPEC_PATH}."),
    (411, "", "set Content-Length. most http clients do this for you when you pass the file as bytes."),
    (413, "", "keep the JSON under 64 KiB and the artwork under 10 MiB. resize the image before sending."),
    (415, "", 'send JSON with "Content-Type: application/json", or multipart/form-data when you upload artwork.'),
    (422, "artwork", "try another image. PNG or JPEG under 10 MiB and 40 megapixels works."),
    (422, "", 'that template can\'t render right now. try "black" and tell me on discord which slug broke.'),
    (429, "", "you hit the per-ip limit. wait Retry-After seconds, then try again. if your app needs more, ask on discord."),
    (502, "", "check the username exists on that service and its listens are public. if it does, the service is probably down, try again in a few minutes."),
    (503, "", "the server is busy. wait Retry-After seconds, then retry with backoff. a few times at most."),
)


def error_hint(status: int, message: str) -> str:
    text = (message or "").lower()
    for code, words, hint in ERROR_HINTS:
        if code == status and words in text:
            return hint
    return ""


def error_body(code: str, message: str, status: int, hint: str = "") -> dict:
    body = {"code": code, "message": message}
    hint = hint or error_hint(status, message)
    if hint:
        body["hint"] = hint
    body["docs"] = "https://wrapped.devmatei.com/developers"
    return {"error": body}


def api_http_error_response(error: HTTPException) -> Response:
    response = jsonify(error_body(error.name.lower().replace(" ", "_"), error.description, error.code or 500))
    response.status_code = error.code or 500
    original_response = error.get_response()
    if original_response.headers.get("Retry-After"):
        response.headers["Retry-After"] = original_response.headers["Retry-After"]
    elif response.status_code == 503:
        response.headers["Retry-After"] = "2"
    _add_api_cors_headers(response)
    return response


@bp.errorhandler(Exception)
def handle_unexpected_error(error: Exception):
    return api_internal_error_response(error)


def api_internal_error_response(error: Exception) -> Response:
    logger.exception("Unhandled API error", exc_info=error)
    response = jsonify(error_body(
        "internal_error", "The request could not be completed.", 500,
        hint="not your fault. if it keeps happening, open an issue with the request body (without usernames).",
    ))
    response.status_code = 500
    _add_api_cors_headers(response)
    return response


def _add_api_cors_headers(response: Response) -> Response:
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, If-None-Match, X-Wrapped-Client"
    response.headers["Access-Control-Expose-Headers"] = "ETag, Retry-After"
    response.headers["Access-Control-Max-Age"] = "600"
    return response


@bp.after_request
def add_cors_headers(response: Response) -> Response:
    return _add_api_cors_headers(response)


def _clean_text(value, field: str, *, required: bool = True) -> str:
    if not isinstance(value, str):
        abort(400, description=f"{field} must be a string.")
    cleaned = " ".join(value.split())
    if required and not cleaned:
        abort(400, description=f"{field} must not be empty.")
    if len(cleaned) > MAX_TEXT_LENGTH:
        abort(400, description=f"{field} must be at most {MAX_TEXT_LENGTH} characters.")
    if any(not character.isprintable() for character in cleaned):
        abort(400, description=f"{field} contains unsupported characters.")
    return cleaned


def _ranked_items(value, field: str) -> list[str]:
    if not isinstance(value, list):
        abort(400, description=f"{field} must be an array of strings.")
    if len(value) > MAX_RANKED_ITEMS:
        abort(400, description=f"{field} may contain at most {MAX_RANKED_ITEMS} items.")
    return [_clean_text(item, f"{field}[{index}]") for index, item in enumerate(value)]


def _decode_data_image(value, field: str, max_bytes: int) -> bytes:
    if not isinstance(value, str):
        abort(400, description=f"{field} must be a base64 PNG, JPEG, or WebP data URL.")
    match = re.fullmatch(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/]+={0,2})", value, re.IGNORECASE)
    if not match:
        abort(400, description=f"{field} must be a base64 PNG, JPEG, or WebP data URL.")
    try:
        image_data = base64.b64decode(match.group(2), validate=True)
    except ValueError:
        abort(400, description=f"{field} contains invalid base64 data.")
    if not image_data or len(image_data) > max_bytes:
        abort(400, description=f"{field} exceeds its {max_bytes}-byte image limit.")
    return image_data


def _image_dimensions(image_data: bytes) -> tuple[int, int] | None:
    if image_data.startswith(b"\x89PNG\r\n\x1a\n") and len(image_data) >= 24:
        return struct.unpack(">II", image_data[16:24])
    if image_data[:3] == b"GIF" and len(image_data) >= 10:
        return struct.unpack("<HH", image_data[6:10])
    if image_data[:4] == b"RIFF" and image_data[8:12] == b"WEBP" and len(image_data) >= 25:
        chunk = image_data[12:16]
        if chunk == b"VP8X" and len(image_data) >= 30:
            width = int.from_bytes(image_data[24:27], "little") + 1
            height = int.from_bytes(image_data[27:30], "little") + 1
            return width, height
        if chunk == b"VP8 " and len(image_data) >= 30 and image_data[23:26] == b"\x9d\x01\x2a":
            width, height = struct.unpack("<HH", image_data[26:30])
            return width & 0x3FFF, height & 0x3FFF
        if chunk == b"VP8L" and len(image_data) >= 25 and image_data[20] == 0x2F:
            width = 1 + image_data[21] + ((image_data[22] & 0x3F) << 8)
            height = 1 + ((image_data[22] & 0xC0) >> 6) + (image_data[23] << 2) + ((image_data[24] & 0x0F) << 10)
            return width, height
    if image_data[:2] == b"\xff\xd8":
        index = 2
        while index + 4 <= len(image_data):
            if image_data[index] != 0xFF:
                index += 1
                continue
            while index < len(image_data) and image_data[index] == 0xFF:
                index += 1
            if index >= len(image_data):
                break
            marker = image_data[index]
            index += 1
            if marker in {0xD8, 0xD9} or 0xD0 <= marker <= 0xD7:
                continue
            if index + 2 > len(image_data):
                break
            segment_size = int.from_bytes(image_data[index:index + 2], "big")
            if segment_size < 2 or index + segment_size > len(image_data):
                break
            if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
                height, width = struct.unpack(">HH", image_data[index + 3:index + 7])
                return width, height
            index += segment_size
    return None


def _validate_image_dimensions(image_data: bytes, field: str) -> bool:
    dimensions = _image_dimensions(image_data)
    if not dimensions or min(dimensions) < 1:
        abort(400, description=f"{field} must be a valid PNG, JPEG, WebP, or GIF image.")
    if dimensions[0] * dimensions[1] > MAX_SOURCE_IMAGE_PIXELS:
        abort(400, description=f"{field} exceeds the {MAX_SOURCE_IMAGE_PIXELS}-pixel image limit.")
    return True


def _custom_data(raw: dict) -> tuple[dict, bytes | None]:
    if not isinstance(raw, dict):
        abort(400, description="data must be an object.")
    unknown = set(raw) - CUSTOM_FIELDS
    if unknown:
        abort(400, description=f"Unsupported data fields: {', '.join(sorted(unknown))}.")

    artists = _ranked_items(raw.get("artists", []), "data.artists")
    tracks = _ranked_items(raw.get("tracks", []), "data.tracks")
    albums = _ranked_items(raw.get("albums", []), "data.albums")
    if not artists and not tracks:
        abort(400, description="data must include at least one artist or track.")

    minutes_value = raw.get("minutes", "0")
    if isinstance(minutes_value, bool) or not isinstance(minutes_value, (str, int)):
        abort(400, description="data.minutes must be a string or non-negative integer.")
    minutes = str(minutes_value) if isinstance(minutes_value, int) else _clean_text(
        minutes_value,
        "data.minutes",
        required=False,
    )
    if (
        len(minutes) > MAX_TEXT_LENGTH
        or (isinstance(minutes_value, int) and minutes_value < 0)
        or (minutes.startswith("-") and minutes[1:].replace(",", "").replace(".", "").isdigit())
    ):
        abort(400, description="data.minutes must be a non-negative value of at most 120 characters.")

    genre = _clean_text(raw.get("genre", "No genre"), "data.genre")
    period = raw.get("period")
    if period is not None:
        if not isinstance(period, dict) or set(period) - {"label"}:
            abort(400, description="data.period may contain only a label string.")
        period = {"label": _clean_text(period.get("label"), "data.period.label")}

    artwork = raw.get("artwork")
    artwork_data = _decode_data_image(artwork, "data.artwork", MAX_CUSTOM_ARTWORK_BYTES) if artwork is not None else None
    if artwork_data:
        _validate_image_dimensions(artwork_data, "data.artwork")
    data = {"artists": artists, "tracks": tracks, "albums": albums, "minutes": minutes, "genre": genre, "period": period}
    return data, artwork_data


def _optional_albums(fetch) -> list:
    try:
        return fetch()
    except Exception:
        current_app.logger.info("Top albums lookup failed, rendering without albums", exc_info=True)
        return []


def _provider_request(source: dict) -> tuple[str, str, object, int]:
    service = source.get("provider")
    if not isinstance(service, str):
        abort(400, description="source.provider must be a string.")
    unknown = set(source) - {"type", "provider", "username", "range", "limit"}
    if unknown:
        abort(400, description=f"Unsupported provider source fields: {', '.join(sorted(unknown))}.")
    if service not in PROVIDER_SERVICES:
        if service in ("navidrome", "jellyfin"):
            abort(400, description=f"{service.capitalize()} is browser-only in this project; use custom data with this API.")
        abort(400, description="source.provider must be listenbrainz, sonosphere, lastfm, or librefm.")

    username = _clean_text(source.get("username"), "source.username")
    selected_range = source.get("range", {"preset": "this_year"})
    if not isinstance(selected_range, dict) or set(selected_range) - {"preset", "month", "year", "start", "end"}:
        abort(400, description="source.range must contain preset and optional month, year, start and end.")
    preset = selected_range.get("preset", "this_year")
    if not isinstance(preset, str):
        abort(400, description="source.range.preset must be a string.")
    if preset == "specific_month":
        if (
            isinstance(selected_range.get("month"), bool)
            or not isinstance(selected_range.get("month"), int)
            or isinstance(selected_range.get("year"), bool)
            or not isinstance(selected_range.get("year"), int)
        ):
            abort(400, description="specific_month needs integer month and year values.")
    elif preset == "specific_year":
        if "month" in selected_range:
            abort(400, description="month is only accepted with the specific_month period.")
        if isinstance(selected_range.get("year"), bool) or not isinstance(selected_range.get("year"), int):
            abort(400, description="specific_year needs an integer year value.")
    elif preset == "custom":
        if "month" in selected_range or "year" in selected_range:
            abort(400, description="custom takes start and end dates, not month and year.")
        if not isinstance(selected_range.get("start"), str) or not isinstance(selected_range.get("end"), str):
            abort(400, description="custom needs start and end dates as YYYY-MM-DD strings.")
    elif "month" in selected_range or "year" in selected_range:
        abort(400, description="month and year are only accepted with the specific_month or specific_year periods.")
    if preset != "custom" and ("start" in selected_range or "end" in selected_range):
        abort(400, description="start and end are only accepted with the custom period.")
    try:
        range_obj = resolve_preset(
            preset,
            month=selected_range.get("month"),
            year=selected_range.get("year"),
            start=selected_range.get("start"),
            end=selected_range.get("end"),
        )
    except (TypeError, ValueError):
        abort(400, description="source.range is not a valid period.")

    item_count = source.get("limit", DEFAULT_PROVIDER_ITEM_COUNT)
    if type(item_count) is not int or not 1 <= item_count <= MAX_RANKED_ITEMS:
        abort(400, description=f"source.limit must be an integer from 1 to {MAX_RANKED_ITEMS}.")
    count = clamp_top_number(item_count)
    return service, username, range_obj, count


_provider_pool = ThreadPoolExecutor(max_workers=24, thread_name_prefix="api-provider")


def _background(fn, *args) -> Future:
    # copy the request context so logging, stats and app config still work in the thread
    return _provider_pool.submit(contextvars.copy_context().run, fn, *args)


def _provider_stats(service: str, username: str, range_obj, count: int) -> dict:
    if service in LB_COMPATIBLE_SERVICES:
        jobs = {
            "artists": lambda: [item.get("artist_name", "Unknown artist") for item in get_top_artists_payload(username, count, range_obj=range_obj, service=service)],
            "tracks": lambda: [item.get("track_name", "Unknown track") for item in get_top_tracks_payload(username, count, range_obj=range_obj, service=service)],
            "albums": lambda: _optional_albums(
                lambda: [item.get("release_name", "Unknown album") for item in get_top_releases_payload(username, count, range_obj=range_obj, service=service)]
            ),
            "minutes": lambda: estimate_total_listen_minutes(username, range_obj=range_obj, service=service),
            "genre": lambda: get_top_genre(username, range_obj=range_obj, service=service),
        }
    else:
        jobs = {
            "artists": lambda: get_lastfm_top_artists(username, count, range_obj=range_obj, service=service),
            "tracks": lambda: get_lastfm_top_tracks(username, count, range_obj=range_obj, service=service),
            "albums": lambda: _optional_albums(lambda: get_lastfm_top_albums(username, count, range_obj=range_obj, service=service)),
            "minutes": lambda: estimate_lastfm_listen_minutes(username, range_obj=range_obj, service=service),
            "genre": lambda: get_lastfm_top_genre(username, range_obj=range_obj, service=service),
        }
    futures = {name: _background(job) for name, job in jobs.items()}
    try:
        results = {name: future.result() for name, future in futures.items()}
    except Exception:
        logger.exception("Provider lookup failed for %s", service)
        abort(502, description="The selected music provider could not return Wrapped data.")
    artists, tracks, albums = results["artists"], results["tracks"], results["albums"]
    minutes, genre = results["minutes"], results["genre"]

    data = {
        "artists": [_clean_text(value, "provider artist") for value in artists[:count]],
        "tracks": [_clean_text(value, "provider track") for value in tracks[:count]],
        "albums": [_clean_text(value, "provider album") for value in albums[:count]],
        "minutes": str(minutes),
        "genre": _clean_text(genre or "No genre", "provider genre"),
        "period": {
            "preset": range_obj.preset,
            "label": range_obj.label,
            "kind": range_obj.kind,
            "start_ts": range_obj.start_ts,
            "end_ts": range_obj.end_ts,
            "is_custom": range_obj.is_custom,
        },
    }
    return data



def _provider_data(source: dict) -> tuple[dict, dict, object]:
    service, username, range_obj, count = _provider_request(source)
    data = _provider_stats(service, username, range_obj, count)
    return data, {"type": "provider", "provider": service, "username": username}, range_obj


def _read_payload() -> tuple[dict, bytes | None]:
    if request.mimetype == "multipart/form-data":
        if request.content_length is None:
            abort(411, description="Multipart requests must include Content-Length.")
        if request.content_length > MAX_MULTIPART_REQUEST_BYTES:
            abort(413, description="Multipart request exceeds the 12 MiB API limit.")
        if set(request.form.keys()) != {"payload"} or set(request.files.keys()) != {"artwork"}:
            abort(400, description="Multipart requests need one JSON payload field and one artwork file.")
        files = request.files.getlist("artwork")
        if len(files) != 1:
            abort(400, description="Multipart requests need exactly one artwork file.")
        artwork_file = files[0]
        artwork_data = artwork_file.stream.read(MAX_UPLOADED_ARTWORK_BYTES + 1)
        artwork_file.close()
        if not artwork_data or len(artwork_data) > MAX_UPLOADED_ARTWORK_BYTES:
            abort(413, description="Artwork file exceeds its 10 MiB upload limit.")
        raw = request.form["payload"]
        if len(raw.encode("utf-8")) > MAX_API_REQUEST_BYTES:
            abort(413, description="Multipart JSON payload exceeds the 64 KiB API limit.")
        try:
            payload = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            abort(400, description="Multipart payload field must contain valid JSON.")
        if not isinstance(payload, dict):
            abort(400, description="Multipart payload field must contain a JSON object.")
        return payload, artwork_data

    if request.mimetype != "application/json":
        abort(415, description="Content-Type must be application/json.")
    if request.content_length is not None and request.content_length > MAX_API_REQUEST_BYTES:
        abort(413, description="Request body exceeds the 64 KiB API limit.")
    raw = request.get_data(cache=True)
    if len(raw) > MAX_API_REQUEST_BYTES:
        abort(413, description="Request body exceeds the 64 KiB API limit.")
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        abort(400, description="Request body must contain valid JSON.")
    if not isinstance(payload, dict):
        abort(400, description="Request body must be a JSON object.")
    return payload, None


def _limit_image_worker() -> None:
    memory_limit = 512 * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (memory_limit, memory_limit))
    resource.setrlimit(resource.RLIMIT_CPU, (8, 8))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


_bwrap_blocked = False


def _in_container() -> bool:
    return os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv")


def _bwrap_command(sandbox: str, worker_path: Path) -> list:
    command = [
        sandbox,
        "--unshare-all",
        "--die-with-parent",
        "--ro-bind", "/usr", "/usr",
        "--ro-bind", "/lib", "/lib",
        "--ro-bind", "/lib64", "/lib64",
        "--ro-bind", "/etc/ld.so.cache", "/etc/ld.so.cache",
        "--dir", "/app",
        "--ro-bind", str(worker_path), "/app/image_sanitizer.py",
        "--dev", "/dev",
        "--tmpfs", "/proc",
        "--tmpfs", "/tmp",
        "--chdir", "/app",
        "--clearenv",
        "--setenv", "HOME", "/tmp",
        "--setenv", "PATH", "/usr/local/bin:/usr/bin:/bin",
        "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
    ]
    if Path(sys.prefix) != Path(sys.base_prefix):
        command.extend(["--ro-bind", sys.prefix, sys.prefix])
    command.extend([sys.executable, "/app/image_sanitizer.py"])
    return command


def _run_sanitizer(command: list, image_data: bytes, **kwargs) -> subprocess.CompletedProcess:
    lock_path = Path("/tmp/make-a-wrapped-image-sanitizer.lock")
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        deadline = time.monotonic() + 10
        while True:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    abort(503, description="The artwork sanitizer is busy. Retry shortly.")
                time.sleep(0.05)
        try:
            return subprocess.run(
                command,
                input=image_data,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=10,
                check=False,
                preexec_fn=_limit_image_worker,
                **kwargs,
            )
        except subprocess.TimeoutExpired:
            abort(422, description="Artwork could not be decoded within the image processing limit.")
        except OSError:
            logger.exception("Artwork sanitizer could not be started")
            abort(503, description="The artwork sanitizer is unavailable.")
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
    finally:
        os.close(lock_fd)


def _bounded_detail(stderr: bytes) -> str:
    raw_detail = stderr.decode("utf-8", errors="replace")
    printable_detail = "".join(char if char.isprintable() else " " for char in raw_detail)
    return " ".join(printable_detail.split())[:500]


def _sanitize_uploaded_artwork(image_data: bytes) -> bytes:
    global _bwrap_blocked
    sandbox = shutil.which("bwrap")
    if not sandbox:
        abort(503, description="The artwork sandbox is unavailable.")
    worker_path = Path(__file__).resolve().parent / "image_sanitizer.py"
    direct = (
        [sys.executable, "-I", str(worker_path)],
        {"env": {"HOME": "/tmp", "PATH": "/usr/local/bin:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}, "cwd": "/tmp"},
    )
    if _bwrap_blocked:
        result = _run_sanitizer(direct[0], image_data, **direct[1])
    else:
        result = _run_sanitizer(_bwrap_command(sandbox, worker_path), image_data)
        # bwrap prefixes its own setup errors, usually missing user namespaces under docker
        if result.returncode and result.stderr.startswith(b"bwrap:"):
            logger.warning("Artwork sandbox could not start: %s", _bounded_detail(result.stderr))
            if not _in_container():
                abort(503, description="The artwork sandbox can't start on this host.")
            # the container is already the isolation boundary, keep the rlimits and a clean env
            _bwrap_blocked = True
            result = _run_sanitizer(direct[0], image_data, **direct[1])
    if result.returncode or not result.stdout or len(result.stdout) > MAX_SANITIZED_ARTWORK_BYTES:
        detail = _bounded_detail(result.stderr)
        if result.returncode:
            logger.warning(
                "Artwork sanitizer exited with status %s: %s",
                result.returncode,
                detail or "no diagnostic output",
            )
        elif not result.stdout:
            logger.warning("Artwork sanitizer returned no output")
        else:
            logger.warning("Artwork sanitizer output exceeded its size limit (%d bytes)", len(result.stdout))
        abort(400, description="Artwork must be a valid PNG, JPEG, or WebP image within the upload and pixel limits.")
    return result.stdout


def _template_background_bytes(template: dict) -> bytes | None:
    background = template.get("background") or {}
    if not isinstance(background, dict):
        abort(422, description="Selected template has an invalid background.")
    if background.get("type") != "image":
        return None
    source = background.get("src", "")
    if isinstance(source, str) and source.startswith("data:image/"):
        image_data = _decode_data_image(source, "template background", TEMPLATE_ASSET_MAX_BYTES)
        dimensions = _image_dimensions(image_data)
        if not dimensions or min(dimensions) < 1 or dimensions[0] * dimensions[1] > MAX_SOURCE_IMAGE_PIXELS:
            abort(422, description="Selected template background is invalid or too large to render.")
        return image_data

    if not isinstance(source, str) or not source.startswith("/"):
        abort(422, description="Selected template has an unsupported image background.")
    if source.startswith("/template-assets/"):
        asset_root = Path(TEMPLATE_ASSET_DIR).resolve()
        resolved = template_store.resolve_template_asset_path(source)
        if not resolved:
            abort(422, description="Selected template background is unavailable.")
        path = Path(resolved).resolve()
    else:
        asset_root = Path(current_app.static_folder).resolve()
        path = (asset_root / source.lstrip("/")).resolve()
    if not path.is_relative_to(asset_root) or not path.is_file():
        abort(422, description="Selected template background is unavailable.")
    try:
        image_data = path.read_bytes()
    except OSError:
        abort(422, description="Selected template background is unavailable.")
    if len(image_data) > TEMPLATE_ASSET_MAX_BYTES:
        abort(422, description="Selected template background exceeds the render limit.")
    dimensions = _image_dimensions(image_data)
    if not dimensions or min(dimensions) < 1 or dimensions[0] * dimensions[1] > MAX_SOURCE_IMAGE_PIXELS:
        abort(422, description="Selected template background is invalid or too large to render.")
    return image_data


def _provider_artwork(source_info: dict, range_obj) -> bytes | None:
    try:
        image = fetch_top_artist_image(
            source_info["username"],
            preferred_source=source_info.get("source", "artist"),
            service=source_info["provider"],
            range_obj=range_obj,
        )
    except (ImageUnavailableError, ImageQueueBusyError):
        return None
    except ImageQueueFullError:
        abort(429, description="Artwork service is busy. Retry shortly.")
    except Exception:
        logger.exception("Provider artwork lookup failed for %s", source_info["provider"])
        return None
    if len(image.content) > MAX_PROVIDER_ARTWORK_BYTES:
        logger.warning("Skipping provider artwork above the API size limit")
        return None
    dimensions = _image_dimensions(image.content)
    if not dimensions:
        logger.warning("Skipping provider artwork with an unsupported image format")
        return None
    if min(dimensions) < 1 or dimensions[0] * dimensions[1] > MAX_SOURCE_IMAGE_PIXELS:
        logger.warning("Skipping provider artwork above the image dimension limit")
        return None
    return image.content


def _artwork_options(value, source_info: dict | None, range_obj) -> tuple[dict, object] | None:
    if value is None:
        if source_info:
            return {**source_info, "source": "artist"}, range_obj
        return None
    if not isinstance(value, dict) or set(value) - {"provider", "username", "source", "range", "enabled", "fit"}:
        abort(400, description="artwork may contain provider, username, source, range, enabled, and fit.")
    if not source_info and set(value) == {"fit"}:
        if not isinstance(value["fit"], str) or value["fit"] not in {"cover", "contain"}:
            abort(400, description="artwork.fit must be cover or contain.")
        return None
    if value.get("enabled", True) is False:
        return None
    if value.get("enabled", True) is not True:
        abort(400, description="artwork.enabled must be a boolean.")

    provider = value.get("provider", source_info.get("provider") if source_info else None)
    if not isinstance(provider, str) or provider not in PROVIDER_SERVICES:
        abort(400, description="artwork.provider must be listenbrainz, sonosphere, lastfm, or librefm.")
    username = value.get("username", source_info.get("username") if source_info else None)
    username = _clean_text(username, "artwork.username")
    art_source = value.get("source", "artist")
    if not isinstance(art_source, str) or art_source not in {"artist", "release"}:
        abort(400, description="artwork.source must be artist or release.")
    fit = value.get("fit", "cover")
    if not isinstance(fit, str) or fit not in {"cover", "contain"}:
        abort(400, description="artwork.fit must be cover or contain.")

    selected_range = value.get("range")
    if selected_range is None:
        selected_range_obj = range_obj or resolve_preset("this_year")
    else:
        if not isinstance(selected_range, dict) or set(selected_range) - {"preset", "month", "year", "start", "end"}:
            abort(400, description="artwork.range must contain preset and optional month, year, start and end.")
        preset = selected_range.get("preset", "this_year")
        if not isinstance(preset, str):
            abort(400, description="artwork.range.preset must be a string.")
        if preset == "specific_month":
            month = selected_range.get("month")
            year = selected_range.get("year")
            if type(month) is not int or type(year) is not int:
                abort(400, description="artwork.range specific_month needs integer month and year values.")
        elif preset == "specific_year":
            if "month" in selected_range:
                abort(400, description="artwork.range month is only accepted with specific_month.")
            if type(selected_range.get("year")) is not int:
                abort(400, description="artwork.range specific_year needs an integer year value.")
        elif preset == "custom":
            if "month" in selected_range or "year" in selected_range:
                abort(400, description="artwork.range custom takes start and end dates, not month and year.")
            if not isinstance(selected_range.get("start"), str) or not isinstance(selected_range.get("end"), str):
                abort(400, description="artwork.range custom needs start and end dates as YYYY-MM-DD strings.")
        elif "month" in selected_range or "year" in selected_range:
            abort(400, description="artwork.range month and year are only accepted with specific_month or specific_year.")
        if preset != "custom" and ("start" in selected_range or "end" in selected_range):
            abort(400, description="artwork.range start and end are only accepted with custom.")
        try:
            selected_range_obj = resolve_preset(
                preset,
                month=selected_range.get("month"),
                year=selected_range.get("year"),
                start=selected_range.get("start"),
                end=selected_range.get("end"),
            )
        except (TypeError, ValueError):
            abort(400, description="artwork.range is not a valid period.")
    return {"type": "provider", "provider": provider, "username": username, "source": art_source}, selected_range_obj


def _render_image(
    template: dict,
    data: dict,
    image_data: bytes | None,
    output_format: str,
    *,
    sample_art: bool = False,
    output_width: int | None = None,
    cobrand: str | None = None,
) -> bytes:
    canvas = template.get("canvas")
    if not isinstance(canvas, dict):
        abort(422, description="Selected template has an invalid canvas size.")
    width = canvas.get("width")
    height = canvas.get("height")
    if (
        type(width) is not int
        or type(height) is not int
        or width < 1
        or height < 1
        or width * height > MAX_CANVAS_PIXELS
    ):
        abort(422, description="Selected template canvas exceeds the render size limit.")

    assets = {}
    background = _template_background_bytes(template)
    if background:
        assets["background"] = base64.b64encode(background).decode("ascii")
    if image_data:
        assets["artwork"] = base64.b64encode(image_data).decode("ascii")
    payload = json.dumps({
        "template": template,
        "data": data,
        "assets": assets,
        "format": output_format,
        "sampleArt": sample_art,
        "outputWidth": output_width,
        "cobrand": cobrand,
    }).encode("utf-8")
    try:
        with node_stats.phase("render"):
            image_bytes = _render_pool.render(payload, timeout=20)
    except renderer.RenderTimeout:
        abort(503, description="The renderer timed out. Retry shortly.")
    except renderer.RenderUnavailable:
        logger.exception("Node Canvas renderer is unavailable")
        abort(503, description="The image renderer is unavailable.")
    except renderer.RenderFailed as error:
        error_text = str(error)[:1000]
        if "exceeds the output size limit" in error_text:
            abort(413, description="Generated image exceeds the 12 MiB output limit.")
        logger.error("Canvas render failed: %s", error_text)
        abort(500, description="The Wrapped image could not be rendered.")
    if not image_bytes:
        logger.error("Canvas renderer returned an empty image")
        abort(500, description="The Wrapped image could not be rendered.")
    return image_bytes


# identical provider requests share one result for a minute, about as long as the stats caches
# keep their data anyway. a retry that lands while the first is still rendering waits for it
_poster_cache = TTLCache(ttl=60, max_size=200, max_bytes=32 * 1024 * 1024, sizeof=lambda value: len(value[0]))


def _poster_key(payload: dict, template: dict) -> str | None:
    try:
        request_part = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        template_part = json.dumps(template, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        return None
    resonus = request.headers.get("X-Wrapped-Client", "").strip().lower() == "resonus"
    digest = hashlib.sha256(f"{request_part}|{template_part}|{resonus}".encode("utf-8")).hexdigest()
    return digest


def _make_poster(payload: dict, uploaded_artwork, selected_template: dict, output_format: str) -> tuple[bytes, dict | None]:
    with node_stats.phase("queue"):
        got_slot = _acquire_render_slot()
    if not got_slot:
        abort(503, description="The render queue is full or timed out. Retry shortly.")
    try:
        range_obj = None
        source_info = None
        image_data = None
        artwork_future = None
        if "source" in payload:
            if uploaded_artwork:
                abort(400, description="Uploaded artwork is supported with custom data requests only.")
            source = payload["source"]
            if not isinstance(source, dict) or source.get("type") != "provider":
                abort(400, description="source.type must be provider.")
            service, username, range_obj, count = _provider_request(source)
            source_info = {"type": "provider", "provider": service, "username": username}
            # start the artwork next to the stats. it's checked again below in the same order as before
            try:
                early_artwork = _artwork_options(payload.get("artwork"), source_info, range_obj)
            except HTTPException:
                early_artwork = None
            if early_artwork and selected_template.get("artwork", {}).get("enabled", True):
                artwork_future = _background(_provider_artwork, *early_artwork)
            with node_stats.phase("fetch stats"):
                data = _provider_stats(service, username, range_obj, count)
        else:
            data, image_data = _custom_data(payload["data"])
            if uploaded_artwork:
                if image_data:
                    abort(400, description="Choose either data.artwork or the multipart artwork file.")
                with node_stats.phase("clean artwork"):
                    image_data = _sanitize_uploaded_artwork(uploaded_artwork)
            elif image_data:
                with node_stats.phase("clean artwork"):
                    image_data = _sanitize_uploaded_artwork(image_data)
            artwork_options_raw = payload.get("artwork")
            if image_data and isinstance(artwork_options_raw, dict) and set(artwork_options_raw) - {"fit"}:
                abort(400, description="Choose either data.artwork or an artwork provider source.")

        artwork_options = _artwork_options(payload.get("artwork"), source_info, range_obj)
        artwork_fit = payload.get("artwork", {}).get("fit", "cover") if isinstance(payload.get("artwork"), dict) else "cover"
        if artwork_options:
            artwork_source, artwork_range = artwork_options
            if selected_template.get("artwork", {}).get("enabled", True) and not image_data:
                with node_stats.phase("artwork"):
                    if artwork_future is not None:
                        image_data = artwork_future.result()
                    else:
                        image_data = _provider_artwork(artwork_source, artwork_range)

        render_template = copy.deepcopy(selected_template)
        if image_data and isinstance(render_template.get("artwork"), dict):
            render_template["artwork"]["contain"] = artwork_fit == "contain"
            if artwork_options and artwork_options[0].get("source") == "release":
                render_template["artwork"]["cropFocus"] = "center"
        # partner watermark only on official templates, community ones keep the normal mark
        cobrand = None
        if selected_template.get("origin") == "official":
            if source_info and source_info.get("provider") == "sonosphere":
                cobrand = "sonosphere"
            elif request.headers.get("X-Wrapped-Client", "").strip().lower() == "resonus":
                cobrand = "resonus"
        image_bytes = _render_image(render_template, data, image_data, output_format, cobrand=cobrand)
    finally:
        _render_slots.release()
    return image_bytes, source_info


@bp.route("/wrapped", methods=["POST", "OPTIONS"])
@rate_limit(IMAGE_RATE_LIMIT)
def generate_wrapped_api() -> Response:
    if request.method == "OPTIONS":
        return current_app.response_class(status=204)
    with node_stats.phase("read body"):
        payload, uploaded_artwork = _read_payload()
    unknown = set(payload) - {"source", "data", "template", "format", "artwork"}
    if unknown:
        abort(400, description=f"Unsupported request fields: {', '.join(sorted(unknown))}.")
    output_format = payload.get("format", "png")
    if not isinstance(output_format, str) or output_format not in {"png", "svg"}:
        abort(400, description="format must be png or svg.")
    if ("source" in payload) == ("data" in payload):
        abort(400, description="Provide either data or source, but not both.")
    template_slug = payload.get("template", "black")
    if not isinstance(template_slug, str) or len(template_slug) > 48:
        abort(400, description="template must be a template slug string.")
    try:
        selected_template = template_store.get_template(template_slug)
    except template_store.TemplateUnavailableError:
        abort(404, description="Template not found.")

    cache_key = None if uploaded_artwork or "source" not in payload else _poster_key(payload, selected_template)
    if cache_key is None:
        image_bytes, source_info = _make_poster(payload, uploaded_artwork, selected_template, output_format)
    else:
        made = []

        def make():
            made.append(True)
            return _make_poster(payload, uploaded_artwork, selected_template, output_format)

        image_bytes, source_info = _poster_cache.get_or_compute(cache_key, make)
        if not made:
            node_stats.record_event("poster from cache")

    try:
        requested_client = request.headers.get("X-Wrapped-Client", "").strip().lower()
        client = requested_client if requested_client in API_STATS_CLIENTS else "unidentified"
        record_generation(
            "api",
            selected_template.get("slug"),
            service=(source_info or {}).get("provider"),
            client=client,
        )
        template_store.record_template_use(selected_template["slug"])
    except Exception:
        logger.exception("Could not record API Wrapped generation")

    content_type = "image/png" if output_format == "png" else "image/svg+xml"
    filename = f"wrapped-{selected_template['slug']}.{output_format}"
    response = current_app.response_class(image_bytes, mimetype=content_type)
    response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _template_or_404(slug: str) -> dict:
    if not template_store.resolve_template_exists(slug):
        abort(404, description="Template not found.")
    try:
        return template_store.get_template(slug)
    except template_store.TemplateUnavailableError:
        abort(404, description="Template not found.")


def _cacheable_json(body: dict, max_age: int) -> Response:
    response = jsonify(body)
    response.headers["Cache-Control"] = f"public, max-age={max_age}, stale-while-revalidate={max_age * 5}"
    response.add_etag()
    return response.make_conditional(request)


@bp.route("/openapi.json", methods=["GET"])
def openapi_spec() -> Response:
    response = current_app.send_static_file("openapi.json")
    response.headers["Cache-Control"] = "public, max-age=3600"
    return response


@bp.route("/templates", methods=["GET"])
@rate_limit(CATALOG_RATE_LIMIT)
def list_templates_api() -> Response:
    try:
        query = catalog.parse_query(request.args)
        body = catalog.page(query)
    except catalog.CatalogQueryError as exc:
        abort(400, description=str(exc))
    return _cacheable_json(body, 60)


@bp.route("/templates/<slug>", methods=["GET"])
@rate_limit(CATALOG_RATE_LIMIT)
def get_template_api(slug: str) -> Response:
    if set(request.args):
        abort(400, description=f"Unsupported query parameters: {', '.join(sorted(request.args))}.")
    template = _template_or_404(slug)
    entry = catalog.find_entry(slug)
    if entry is None:
        abort(404, description="Template not found.")
    definition = {key: value for key, value in copy.deepcopy(template).items() if key not in {"origin", "status", "creator"}}
    background = definition.get("background")
    if isinstance(background, dict) and isinstance(background.get("src"), str) and background["src"].startswith("/"):
        background["src"] = f"{SITE_URL}{background['src']}"
    return _cacheable_json({"template": {**entry, "definition": definition}}, 300)


def _preview_lock(key: str) -> threading.Lock:
    with _preview_locks_guard:
        return _preview_locks.setdefault(key, threading.Lock())


def _store_preview(path: Path, image_bytes: bytes, slug: str, size: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp_path.write_bytes(image_bytes)
    os.replace(tmp_path, path)
    pattern = re.compile(rf"{re.escape(slug)}-[0-9a-f]{{16}}-{size}\.png")
    for stale in path.parent.iterdir():
        if stale != path and pattern.fullmatch(stale.name):
            stale.unlink(missing_ok=True)


def _preview_bytes(slug: str, template: dict, fingerprint: str, size: str) -> bytes:
    path = Path(TEMPLATE_PREVIEW_DIR) / f"{slug}-{fingerprint}-{size}.png"
    try:
        return path.read_bytes()
    except OSError:
        pass
    with _preview_lock(path.name):
        try:
            return path.read_bytes()
        except OSError:
            pass
        if not _acquire_render_slot():
            abort(503, description="The render queue is full or timed out. Retry shortly.")
        try:
            image_bytes = _render_image(
                template,
                PREVIEW_DATA,
                None,
                "png",
                sample_art=True,
                output_width=catalog.PREVIEW_SIZES[size],
            )
        finally:
            _render_slots.release()
        try:
            _store_preview(path, image_bytes, slug, size)
        except OSError:
            logger.exception("Could not cache template preview for %s", slug)
        return image_bytes


@bp.route("/templates/<slug>/preview.png", methods=["GET"])
@rate_limit(PREVIEW_RATE_LIMIT)
def template_preview_api(slug: str) -> Response:
    unknown = set(request.args) - {"size", "v"}
    if unknown:
        abort(400, description=f"Unsupported query parameters: {', '.join(sorted(unknown))}.")
    size = request.args.get("size", "md")
    if size not in catalog.PREVIEW_SIZES:
        abort(400, description="size must be sm, md, or lg.")
    template = _template_or_404(slug)
    fingerprint = catalog.template_fingerprint(template)

    response = current_app.response_class(mimetype="image/png")
    response.set_etag(f"{fingerprint}-{size}")
    if request.args.get("v") == fingerprint:
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    else:
        response.headers["Cache-Control"] = "public, max-age=300, stale-while-revalidate=3600"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cross-Origin-Resource-Policy"] = "cross-origin"
    if request.if_none_match.contains(f"{fingerprint}-{size}"):
        response.status_code = 304
        return response
    response.set_data(_preview_bytes(slug, template, fingerprint, size))
    return response
