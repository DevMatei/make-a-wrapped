"""Track lengths kept on disk so every worker and restart reuses them."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Optional

from .config import TRACK_LENGTH_DB, TRACK_LENGTH_MAX_ROWS

logger = logging.getLogger("wrapped_fm")

_init_lock = threading.Lock()
_ready = False
_writes = 0
_PRUNE_EVERY = 500


def _connect() -> sqlite3.Connection:
    global _ready
    path = Path(TRACK_LENGTH_DB)
    conn = sqlite3.connect(str(path), timeout=2, isolation_level=None)
    conn.execute("PRAGMA busy_timeout = 2000")
    if not _ready:
        with _init_lock:
            if not _ready:
                path.parent.mkdir(parents=True, exist_ok=True)
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS lengths ("
                    " key TEXT PRIMARY KEY, ms INTEGER NOT NULL, added INTEGER NOT NULL)"
                )
                conn.execute("CREATE INDEX IF NOT EXISTS lengths_added ON lengths (added)")
                _ready = True
    return conn


def track_key(artist: str, track: str) -> str:
    return f"t:{artist.strip().casefold()}\x1f{track.strip().casefold()}"[:400]


def get(key: str) -> Optional[int]:
    try:
        with closing(_connect()) as conn:
            row = conn.execute("SELECT ms FROM lengths WHERE key = ?", (key,)).fetchone()
    except sqlite3.Error:
        return None
    return int(row[0]) if row else None


def put(key: str, ms: int) -> None:
    global _writes
    # anything outside 10s to 1h is a bad lookup, not worth keeping
    if not 10_000 <= ms <= 3_600_000:
        return
    try:
        with closing(_connect()) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO lengths (key, ms, added) VALUES (?, ?, ?)",
                (key, int(ms), int(time.time())),
            )
            _writes += 1
            if _writes % _PRUNE_EVERY == 0:
                _prune(conn)
    except sqlite3.Error as exc:
        logger.debug("track length store write failed: %s", exc)


def _prune(conn: sqlite3.Connection) -> None:
    total = conn.execute("SELECT COUNT(*) FROM lengths").fetchone()[0]
    extra = total - TRACK_LENGTH_MAX_ROWS
    if extra > 0:
        conn.execute(
            "DELETE FROM lengths WHERE key IN (SELECT key FROM lengths ORDER BY added LIMIT ?)",
            (extra,),
        )
