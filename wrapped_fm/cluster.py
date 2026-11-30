"""Helpers for running more than one node.

Nodes talk to each other over /internal/* with a shared bearer secret. A single
node setup (no CLUSTER_SECRET) never makes any of these calls.
"""

from __future__ import annotations

import base64
import hmac
import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import requests
from flask import Request, abort

from .config import (
    CLUSTER_PEERS,
    CLUSTER_PRIMARY,
    CLUSTER_SECRET,
    CLUSTER_STATE_DIR,
    CLUSTER_SYNC_INTERVAL,
    CLUSTER_TIMEOUT,
    NODE_ID,
)

try:
    import fcntl
except ImportError:
    fcntl = None

logger = logging.getLogger("wrapped_fm")

_running: Dict[str, threading.Lock] = {}
_running_guard = threading.Lock()

OUTBOX_LIMIT = 500
PRIMARY_RETRY_AFTER = 30.0
_primary_down_until = 0.0


class PrimaryUnavailableError(Exception):
    """Raised when the primary node can't be reached."""


class OutboxFullError(Exception):
    """Raised when too many writes are already waiting for the primary."""


class ForwardedError(Exception):
    """An error response passed back from the primary."""

    def __init__(self, status: int, description: str) -> None:
        super().__init__(description)
        self.status = status
        self.description = description


def enabled() -> bool:
    return bool(CLUSTER_SECRET and (CLUSTER_PEERS or CLUSTER_PRIMARY))


def is_replica() -> bool:
    return bool(CLUSTER_SECRET and CLUSTER_PRIMARY)


def peers():
    return list(CLUSTER_PEERS) if CLUSTER_SECRET else []


def check_secret(provided: Optional[str]) -> bool:
    if not CLUSTER_SECRET or not provided:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), CLUSTER_SECRET.encode("utf-8"))


def require_node(req: Request) -> None:
    header = req.headers.get("Authorization", "")
    if not check_secret(header[7:] if header.startswith("Bearer ") else ""):
        abort(404)


def _headers() -> Dict[str, str]:
    return {"Authorization": f"Bearer {CLUSTER_SECRET}", "X-Wrapped-Node": NODE_ID}


def peer_get(base: str, path: str, **kwargs) -> requests.Response:
    kwargs.setdefault("timeout", CLUSTER_TIMEOUT)
    return requests.get(f"{base}{path}", headers=_headers(), **kwargs)


def peer_post(base: str, path: str, **kwargs) -> requests.Response:
    kwargs.setdefault("timeout", CLUSTER_TIMEOUT)
    headers = {**(kwargs.pop("headers", None) or {}), **_headers()}
    return requests.post(f"{base}{path}", headers=headers, **kwargs)


def fetch_from_peers(path: str) -> Optional[requests.Response]:
    """Return the first 200 response for path from any peer."""
    for base in peers():
        try:
            response = peer_get(base, path)
        except requests.RequestException as error:
            logger.warning("Peer %s unreachable for %s: %s", base, path, error)
            continue
        if response.status_code == 200:
            return response
    return None


def push_to_peers(path: str, payload: Dict[str, Any]) -> None:
    """Best effort fire and forget POST to every peer."""
    targets = peers()
    if not targets:
        return

    def run() -> None:
        for base in targets:
            try:
                peer_post(base, path, json=payload)
            except requests.RequestException as error:
                logger.warning("Push to %s%s failed: %s", base, path, error)

    threading.Thread(target=run, name="cluster-push", daemon=True).start()


def _mark_primary_down() -> None:
    global _primary_down_until
    _primary_down_until = time.time() + PRIMARY_RETRY_AFTER


def call_primary(action: str, **kwargs) -> Dict[str, Any]:
    # skip the timeout for a bit once we know the primary is down
    if time.time() < _primary_down_until:
        raise PrimaryUnavailableError
    try:
        response = peer_post(CLUSTER_PRIMARY, f"/internal/templates/{action}", **kwargs)
    except requests.RequestException as error:
        logger.warning("Primary unreachable for %s: %s", action, error)
        _mark_primary_down()
        raise PrimaryUnavailableError from error
    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code >= 500:
        _mark_primary_down()
        raise PrimaryUnavailableError
    if response.status_code >= 400:
        description = body.get("description") if isinstance(body, dict) else None
        raise ForwardedError(response.status_code, description or "Request failed.")
    return body if isinstance(body, dict) else {}


def _outbox() -> Path:
    return Path(CLUSTER_STATE_DIR) / "outbox"


def outbox_size() -> int:
    try:
        return sum(1 for name in os.listdir(_outbox()) if name.endswith(".json"))
    except OSError:
        return 0


def queue_for_primary(action: str, *, json_body=None, data=None, files=None, headers=None) -> None:
    """Keep a write on disk until the primary is back."""
    if outbox_size() >= OUTBOX_LIMIT:
        raise OutboxFullError
    entry = {
        "action": action,
        "json": json_body,
        "data": data,
        "headers": headers,
        "files": {
            field: [name, base64.b64encode(content).decode("ascii"), content_type]
            for field, (name, content, content_type) in (files or {}).items()
        },
    }
    directory = _outbox()
    directory.mkdir(parents=True, exist_ok=True)
    name = f"{time.time_ns():020d}-{uuid.uuid4().hex[:8]}.json"
    tmp_path = directory / f".{name}.tmp"
    tmp_path.write_text(json.dumps(entry), encoding="utf-8")
    os.replace(tmp_path, directory / name)


def flush_outbox() -> int:
    """Send queued writes to the primary in order. Returns how many are still waiting."""
    try:
        names = sorted(name for name in os.listdir(_outbox()) if name.endswith(".json"))
    except OSError:
        return 0
    for index, name in enumerate(names):
        path = _outbox() / name
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            files = {
                field: (item[0], base64.b64decode(item[1]), item[2])
                for field, item in (entry.get("files") or {}).items()
            }
            kwargs = {key: entry[key] for key in ("json", "data", "headers") if entry.get(key) is not None}
            if files:
                kwargs["files"] = files
            action = entry["action"]
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            logger.warning("Dropping unreadable outbox entry %s", name)
            path.unlink(missing_ok=True)
            continue
        try:
            response = peer_post(CLUSTER_PRIMARY, f"/internal/templates/{action}", **kwargs)
        except requests.RequestException as error:
            logger.info("Primary still unreachable, %d queued: %s", len(names) - index, error)
            return len(names) - index
        if response.status_code >= 500:
            return len(names) - index
        if response.status_code >= 400:
            logger.warning("Primary rejected queued %s (%s), dropping it", action, response.status_code)
        path.unlink(missing_ok=True)
    return 0


def _claim(key: str, interval: float) -> bool:
    """True for exactly one worker per interval across processes."""
    os.makedirs(CLUSTER_STATE_DIR, exist_ok=True)
    stamp = Path(CLUSTER_STATE_DIR) / f"{key}.stamp"
    with open(f"{stamp}.lock", "a", encoding="utf-8") as lock_file:
        if fcntl is not None:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return False
        try:
            try:
                last = float(stamp.read_text().strip() or "0")
            except (OSError, ValueError):
                last = 0.0
            now = time.time()
            if now - last < interval:
                return False
            stamp.write_text(str(now))
            return True
        finally:
            if fcntl is not None:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def every(key: str, interval: float, job: Callable[[], Any]) -> None:
    """Run job in the background at most once per interval across all workers."""
    with _running_guard:
        lock = _running.setdefault(key, threading.Lock())
    if not lock.acquire(blocking=False):
        return
    try:
        claimed = _claim(key, interval)
    except OSError:
        claimed = False
    if not claimed:
        lock.release()
        return

    def run() -> None:
        try:
            job()
        except Exception:
            logger.exception("Background job %s failed", key)
        finally:
            lock.release()

    threading.Thread(target=run, name=f"cluster-{key}", daemon=True).start()


def maybe_flush_outbox() -> None:
    if is_replica() and outbox_size():
        every("outbox", CLUSTER_SYNC_INTERVAL, flush_outbox)
