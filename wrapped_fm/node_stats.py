"""Private per-node numbers for the admin page: traffic, upstream apis, renders, host load."""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import threading
import time
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import requests
from flask import g, has_request_context, request

from . import cluster, cluster_check, discord, metrics
from .config import COUNTER_DB, TRACK_LENGTH_DB

logger = logging.getLogger("wrapped_fm")

STATS_DIR = Path(os.getenv("NODE_STATS_DIR") or Path(COUNTER_DB).parent / "node-stats")
WINDOW_MINUTES = 60
FLUSH_EVERY = 15.0
WORKER_STALE = 90.0
LATENCY_SAMPLES = 400
SLOW_SECONDS = float(os.getenv("APP_SLOW_REQUEST_SECONDS", "3"))

_lock = threading.Lock()
_started = time.time()
_last_flush = 0.0
_minutes: Dict[int, Dict[str, Any]] = {}
_latency: Dict[str, List[float]] = defaultdict(list)
_slow: deque = deque(maxlen=30)


def _bucket() -> Dict[str, Any]:
    minute = int(time.time() // 60)
    bucket = _minutes.get(minute)
    if bucket is None:
        bucket = _minutes[minute] = {"requests": defaultdict(int), "endpoints": defaultdict(int), "upstream": {},
                                     "renders": defaultdict(int), "events": defaultdict(int)}
        for old in [key for key in _minutes if key <= minute - WINDOW_MINUTES]:
            del _minutes[old]
    return bucket


def _sample(key: str, seconds: float) -> None:
    samples = _latency[key]
    samples.append(round(seconds * 1000, 1))
    if len(samples) > LATENCY_SAMPLES:
        del samples[: len(samples) - LATENCY_SAMPLES]


def route_group(path: str) -> str:
    if path.startswith("/api/v1/"):
        return "api"
    if path.startswith("/internal/"):
        return "internal"
    if path.startswith("/api/"):
        return "site api"
    if path.startswith(("/js/", "/font/", "/img/", "/templates/", "/favicon")) or "." in path.rsplit("/", 1)[-1]:
        return "static"
    return "pages"


def _status_class(status: int) -> str:
    return "429" if status == 429 else f"{status // 100}xx"


@contextmanager
def phase(name: str):
    """times a step of the current request, shown when the request turns out slow"""
    started = time.perf_counter()
    try:
        yield
    finally:
        if has_request_context():
            phases = g.setdefault("phases", {})
            phases[name] = phases.get(name, 0.0) + time.perf_counter() - started


def _request_upstream(host: str, seconds: float, failed: bool) -> None:
    if not has_request_context():
        return
    calls = g.setdefault("upstream_calls", {})
    entry = calls.setdefault(host, [0, 0.0, 0])
    entry[0] += 1
    entry[1] += seconds
    entry[2] += int(failed)


def _ms(seconds: float) -> int:
    return int(round(seconds * 1000))


def _record_slow(group: str, endpoint: Optional[str], status: int, seconds: float) -> None:
    phases = {name: _ms(value) for name, value in (g.get("phases") or {}).items() if value >= 0.01}
    upstream = {host: {"calls": calls, "ms": _ms(spent), "failed": failed}
                for host, (calls, spent, failed) in (g.get("upstream_calls") or {}).items()}
    client = request.headers.get("X-Wrapped-Client", "").strip().lower()[:24]
    entry = {
        "at": int(time.time()),
        "group": group,
        "endpoint": (endpoint or "?").split(".")[-1],
        "status": status,
        "ms": _ms(seconds),
        "phases": phases,
        "upstream": upstream,
        "client": client,
        "bytes_in": request.content_length or 0,
        "pid": os.getpid(),
    }
    with _lock:
        _slow.append(entry)
    accounted = sum(phases.values())
    parts = [f"{name} {value / 1000:.1f}s" for name, value in sorted(phases.items(), key=lambda item: -item[1])]
    if accounted < entry["ms"] * 0.8:
        parts.append(f"untimed {(entry['ms'] - accounted) / 1000:.1f}s")
    hosts = ", ".join(f"{host} {value['calls']}x {value['ms'] / 1000:.1f}s" for host, value in upstream.items())
    logger.warning(
        "slow request: %s %s -> %s in %.1fs (%s)%s%s%s",
        group, entry["endpoint"], status, seconds, ", ".join(parts) or "no steps timed",
        f" upstream: {hosts}" if hosts else "",
        f" client={client}" if client else "",
        f" in={entry['bytes_in'] / 1024:.1f}KB" if entry["bytes_in"] else "",
    )


def record_request(path: str, status: int, seconds: float, endpoint: Optional[str] = None) -> None:
    group = route_group(path)
    if seconds >= SLOW_SECONDS and group != "static" and has_request_context():
        try:
            _record_slow(group, endpoint, status, seconds)
        except Exception:
            logger.debug("could not record a slow request", exc_info=True)
    with _lock:
        bucket = _bucket()
        bucket["requests"][f"{group}|{_status_class(status)}"] += 1
        if endpoint and group != "static":
            bucket["endpoints"][f"{endpoint}|{_status_class(status)}"] += 1
        if group != "static":
            _sample(group, seconds)
    maybe_flush()


def record_upstream(url: str, status: Optional[int], seconds: float) -> None:
    host = urlsplit(url).hostname or "?"
    with _lock:
        _request_upstream(host, seconds, status is None or status >= 500)
        entry = _bucket()["upstream"].setdefault(host, {"calls": 0, "errors": 0, "limited": 0, "ms": 0.0})
        entry["calls"] += 1
        entry["ms"] += seconds * 1000
        if status is None or status >= 500:
            entry["errors"] += 1
        elif status == 429:
            entry["limited"] += 1


def record_event(name: str) -> None:
    with _lock:
        _bucket()["events"][name] += 1


def record_render(seconds: float, ok: bool) -> None:
    with _lock:
        _bucket()["renders"]["ok" if ok else "failed"] += 1
        if ok:
            _sample("render", seconds)


def _rss_mb() -> Optional[float]:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024, 1)
    except (OSError, ValueError, IndexError):
        pass
    return None


def _worker_snapshot() -> Dict[str, Any]:
    with _lock:
        minutes = {
            str(minute): {
                "requests": dict(bucket["requests"]),
                "endpoints": dict(bucket["endpoints"]),
                "events": dict(bucket["events"]),
                "upstream": {host: dict(entry) for host, entry in bucket["upstream"].items()},
                "renders": dict(bucket["renders"]),
            }
            for minute, bucket in _minutes.items()
        }
        latency = {key: list(values) for key, values in _latency.items()}
        slow = list(_slow)
    return {"pid": os.getpid(), "started": _started, "written": time.time(), "rss_mb": _rss_mb(),
            "minutes": minutes, "latency": latency, "slow": slow}


def maybe_flush(force: bool = False) -> None:
    global _last_flush
    now = time.time()
    if not force and now - _last_flush < FLUSH_EVERY:
        return
    _last_flush = now
    try:
        STATS_DIR.mkdir(parents=True, exist_ok=True)
        target = STATS_DIR / f"worker-{os.getpid()}.json"
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(_worker_snapshot()), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        pass


def _workers() -> List[Dict[str, Any]]:
    maybe_flush(force=True)
    now = time.time()
    workers = []
    for path in STATS_DIR.glob("worker-*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if now - data.get("written", 0) > WORKER_STALE:
            path.unlink(missing_ok=True)
            continue
        workers.append(data)
    return workers


def _percentile(values: List[float], share: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * share))]


def _traffic(workers: List[Dict[str, Any]]) -> Dict[str, Any]:
    now_minute = int(time.time() // 60)
    by_group: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    last5: Dict[str, int] = defaultdict(int)
    upstream5: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    renders5: Dict[str, int] = defaultdict(int)
    upstream: Dict[str, Dict[str, float]] = {}
    renders: Dict[str, int] = defaultdict(int)
    endpoints: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    events: Dict[str, int] = defaultdict(int)
    per_minute = [0] * WINDOW_MINUTES
    latency: Dict[str, List[float]] = defaultdict(list)
    for worker in workers:
        for key, values in (worker.get("latency") or {}).items():
            latency[key].extend(values)
        for minute, bucket in (worker.get("minutes") or {}).items():
            age = now_minute - int(minute)
            if not 0 <= age < WINDOW_MINUTES:
                continue
            for key, count in bucket.get("requests", {}).items():
                group, status = key.split("|", 1)
                by_group[group][status] += count
                if group != "static":
                    per_minute[WINDOW_MINUTES - 1 - age] += count
                    if age < 5:
                        last5[status] += count
            for host, entry in bucket.get("upstream", {}).items():
                if age < 5:
                    for field in ("calls", "errors", "limited"):
                        upstream5[host][field] += entry.get(field, 0)
                total = upstream.setdefault(host, {"calls": 0, "errors": 0, "limited": 0, "ms": 0.0})
                for field in total:
                    total[field] += entry.get(field, 0)
            for key, count in bucket.get("renders", {}).items():
                renders[key] += count
                if age < 5:
                    renders5[key] += count
            for key, count in bucket.get("endpoints", {}).items():
                name, status = key.rsplit("|", 1)
                endpoints[name][status] += count
            for key, count in bucket.get("events", {}).items():
                events[key] += count
    return {
        "requests": {group: dict(statuses) for group, statuses in by_group.items()},
        "last_5_minutes": dict(last5),
        "upstream_5_minutes": {host: dict(entry) for host, entry in upstream5.items()},
        "renders_5_minutes": dict(renders5),
        "per_minute": per_minute,
        "latency_ms": {
            key: {"p50": _percentile(values, 0.5), "p95": _percentile(values, 0.95), "samples": len(values)}
            for key, values in latency.items()
        },
        "upstream": {
            host: {"calls": int(entry["calls"]), "errors": int(entry["errors"]), "limited": int(entry["limited"]),
                   "avg_ms": round(entry["ms"] / entry["calls"], 1) if entry["calls"] else None}
            for host, entry in sorted(upstream.items(), key=lambda item: -item[1]["calls"])
        },
        "renders": dict(renders),
        "endpoints": dict(sorted(((name, dict(statuses)) for name, statuses in endpoints.items()),
                                 key=lambda item: -sum(item[1].values()))[:25]),
        "events": dict(sorted(events.items())),
    }


def _read_first(path: str) -> str:
    try:
        return Path(path).read_text()
    except OSError:
        return ""


def _host() -> Dict[str, Any]:
    host: Dict[str, Any] = {"cpus": os.cpu_count()}
    try:
        host["load"] = [round(value, 2) for value in os.getloadavg()]
    except OSError:
        pass
    memory = {}
    for line in _read_first("/proc/meminfo").splitlines():
        name, _, rest = line.partition(":")
        if name in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
            memory[name] = int(rest.split()[0]) // 1024
    if memory:
        host["memory_mb"] = {"total": memory.get("MemTotal"), "available": memory.get("MemAvailable"),
                             "swap_used": memory.get("SwapTotal", 0) - memory.get("SwapFree", 0)}
    pressure = {}
    for kind in ("cpu", "memory", "io"):
        for line in _read_first(f"/proc/pressure/{kind}").splitlines():
            if line.startswith("some"):
                fields = dict(part.split("=") for part in line.split()[1:])
                pressure[kind] = float(fields.get("avg60", 0))
    if pressure:
        host["pressure_60s"] = pressure
    try:
        usage = shutil.disk_usage(Path(COUNTER_DB).parent)
        host["disk_gb"] = {"total": round(usage.total / 1e9, 1), "free": round(usage.free / 1e9, 1)}
    except OSError:
        pass
    files = {}
    for label, path in (("counters", COUNTER_DB), ("track lengths", TRACK_LENGTH_DB)):
        try:
            files[label] = round(Path(path).stat().st_size / 1e6, 1)
        except OSError:
            pass
    if files:
        host["db_mb"] = files
    uptime = _read_first("/proc/uptime").split()
    if uptime:
        host["uptime_s"] = int(float(uptime[0]))
    return host


def _cluster() -> Dict[str, Any]:
    if not cluster.enabled():
        return {}
    check = {}
    try:
        check = json.loads((Path(cluster.CLUSTER_STATE_DIR) / "check.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return {
        "peers": [{"url": base, "down": cluster.peer_is_down(base)} for base in cluster.peers()],
        "outbox": cluster.outbox_size(),
        "pushes_waiting": cluster.pending_pushes(),
        "check": check,
    }


def snapshot() -> Dict[str, Any]:
    workers = _workers()
    profile = cluster_check.profile()
    return {
        "node": profile["node"],
        "role": profile["role"],
        "version": profile["version"],
        "at": int(time.time()),
        "app": {
            "workers": len(workers),
            "up_since": int(min((w.get("started", time.time()) for w in workers), default=_started)),
            "rss_mb": round(sum(w.get("rss_mb") or 0 for w in workers), 1),
        },
        "traffic": _traffic(workers),
        "slow": sorted((entry for worker in workers for entry in worker.get("slow") or []),
                       key=lambda entry: entry.get("at", 0), reverse=True)[:25],
        "host": _host(),
        "cluster": _cluster(),
    }


def wraps_by_node(days: int = 60) -> Dict[str, Any]:
    since = (datetime.now(timezone.utc).date() - timedelta(days=days - 1)).isoformat()
    try:
        with closing(metrics._connect()) as conn:
            rows = conn.execute(
                "SELECT node, day, SUM(n) FROM counts WHERE metric = ? AND day >= ? GROUP BY node, day",
                (metrics.WRAPPED, since),
            ).fetchall()
    except sqlite3.Error:
        rows = []
    table: Dict[str, Dict[str, int]] = defaultdict(dict)
    for node, day, count in rows:
        table[node][day] = int(count)
    start = datetime.fromisoformat(since).date()
    return {"days": [(start + timedelta(days=offset)).isoformat() for offset in range(days)],
            "nodes": {node: dict(counts) for node, counts in sorted(table.items())}}


USAGE_PREFIXES = {
    "services": metrics.SERVICE_PREFIX,
    "sources": f"{metrics.GENERATION_PREFIX}source:",
    "templates": f"{metrics.GENERATION_PREFIX}template:",
    "api clients": f"{metrics.GENERATION_PREFIX}client:",
    "countries": metrics.COUNTRY_PREFIX,
    "devices": metrics.DEVICE_PREFIX,
}


def usage() -> Dict[str, Any]:
    today = datetime.now(timezone.utc).date()
    cutoffs = {"today": today, "7d": today - timedelta(days=6), "30d": today - timedelta(days=29)}
    columns = ", ".join(f"SUM(CASE WHEN day >= '{day.isoformat()}' THEN n ELSE 0 END)" for day in cutoffs.values())
    try:
        with closing(metrics._connect()) as conn:
            rows = conn.execute(
                f"SELECT metric, {columns} FROM counts WHERE day >= ? GROUP BY metric",
                (cutoffs["30d"].isoformat(),),
            ).fetchall()
    except sqlite3.Error:
        rows = []
    sections: Dict[str, Dict[str, Dict[str, int]]] = {name: {} for name in USAGE_PREFIXES}
    for metric, *values in rows:
        for section, prefix in USAGE_PREFIXES.items():
            if metric.startswith(prefix):
                sections[section][metric[len(prefix):]] = dict(zip(cutoffs, map(int, values)))
                break
    return {
        section: dict(sorted(entries.items(), key=lambda item: -item[1]["30d"])[:15])
        for section, entries in sections.items()
    }


def _peer_snapshot(base: str) -> Dict[str, Any]:
    name = urlsplit(base).hostname or base
    try:
        response = cluster.peer_get(base, "/internal/node/stats")
        if response.status_code == 404:
            return {"node": name, "url": base, "outdated": True}
        response.raise_for_status()
        return response.json()
    except cluster.PeerDownError:
        return {"node": name, "url": base, "error": "failed a moment ago"}
    except (requests.RequestException, ValueError) as error:
        return {"node": name, "url": base, "error": error.__class__.__name__}


_everything_cache: Optional[Tuple[float, Dict[str, Any]]] = None
_everything_lock = threading.Lock()


def everything() -> Dict[str, Any]:
    global _everything_cache
    with _everything_lock:
        if _everything_cache and time.time() - _everything_cache[0] < 15:
            return _everything_cache[1]
        peers = cluster.peers()
        with ThreadPoolExecutor(max_workers=max(1, len(peers))) as pool:
            remote = pool.map(_peer_snapshot, peers)
            with phase("own stats"):
                result = {"nodes": [snapshot()], "wraps": wraps_by_node(), "usage": usage()}
            with phase("peer stats"):
                result["nodes"].extend(remote)
        _everything_cache = (time.time(), result)
        return result


def _state(name: str) -> Dict[str, Any]:
    try:
        return json.loads((STATS_DIR / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(name: str, data: Dict[str, Any]) -> None:
    try:
        STATS_DIR.mkdir(parents=True, exist_ok=True)
        (STATS_DIR / name).write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass


def health_problems(stats: Dict[str, Any]) -> Dict[str, str]:
    problems = {}
    traffic = stats.get("traffic") or {}
    last5 = traffic.get("last_5_minutes") or {}
    total, errors = sum(last5.values()), last5.get("5xx", 0)
    if errors >= 20 and errors / max(total, 1) >= 0.1:
        problems["5xx errors"] = f"{errors} of {total} requests failed with a 5xx in the last 5 minutes"
    for host, entry in (traffic.get("upstream_5_minutes") or {}).items():
        if entry.get("limited", 0) >= 20:
            problems[f"{host} rate limit"] = f"{host} answered 429 {entry['limited']} times in the last 5 minutes"
        if entry.get("errors", 0) >= 20:
            problems[f"{host} failing"] = f"{entry['errors']} failed calls to {host} in the last 5 minutes"
    host = stats.get("host") or {}
    io = (host.get("pressure_60s") or {}).get("io")
    if io is not None and io >= 60:
        problems["io pressure"] = f"io pressure at {io}% over the last minute"
    disk = host.get("disk_gb") or {}
    if disk.get("total") and (disk.get("free", 0) < 2 or disk.get("free", 0) / disk["total"] < 0.05):
        problems["disk almost full"] = f"{disk.get('free')} GB free of {disk['total']} on the data disk"
    memory = host.get("memory_mb") or {}
    if memory.get("total") and memory.get("available") is not None and memory["available"] / memory["total"] < 0.05:
        problems["memory almost gone"] = f"{memory['available']} MB free of {memory['total']}, {memory.get('swap_used', 0)} MB in swap"
    failed = (traffic.get("renders_5_minutes") or {}).get("failed", 0)
    if failed >= 5:
        problems["renders failing"] = f"{failed} poster renders failed in the last 5 minutes"
    outbox = (stats.get("cluster") or {}).get("outbox") or 0
    if outbox >= 20:
        problems["writes stuck for the primary"] = f"{outbox} template writes are waiting for the primary"
    return problems


def check_health() -> None:
    stats = snapshot()
    now = health_problems(stats)
    before = _state("alerts.json")
    for kind, message in now.items():
        if kind not in before:
            discord.health_alert(f"{kind} on {stats['node']}", message)
    for kind in before:
        if kind not in now:
            discord.health_alert(f"{kind} on {stats['node']}", "back to normal", resolved=True)
    _save_state("alerts.json", {kind: before.get(kind, int(time.time())) for kind in now})


def _top(conn, prefix: str, day: str, limit: int = 3) -> List[tuple]:
    rows = conn.execute(
        "SELECT metric, SUM(n) FROM counts WHERE metric LIKE ? AND day = ? GROUP BY metric ORDER BY SUM(n) DESC LIMIT ?",
        (prefix.replace("_", "\\_") + "%", day, limit),
    ).fetchall()
    return [(metric[len(prefix):].replace("-", " "), int(n)) for metric, n in rows]


def daily_summary_if_due() -> None:
    now = datetime.now(timezone.utc)
    today = now.date().isoformat()
    if now.hour < 8 or _state("daily.json").get("sent") == today:
        return
    _save_state("daily.json", {"sent": today})
    day = (now.date() - timedelta(days=1)).isoformat()
    before = (now.date() - timedelta(days=2)).isoformat()
    from . import templates as template_store

    with closing(metrics._connect()) as conn:
        per_node = dict(conn.execute(
            "SELECT node, SUM(n) FROM counts WHERE metric = ? AND day = ? GROUP BY node ORDER BY SUM(n) DESC",
            (metrics.WRAPPED, day),
        ).fetchall())
        previous = conn.execute("SELECT COALESCE(SUM(n), 0) FROM counts WHERE metric = ? AND day = ?",
                                (metrics.WRAPPED, before)).fetchone()[0]
        top = {
            "services": _top(conn, metrics.SERVICE_PREFIX, day),
            "templates": _top(conn, f"{metrics.GENERATION_PREFIX}template:", day),
            "api clients": _top(conn, f"{metrics.GENERATION_PREFIX}client:", day),
            "countries": [(name.upper() if len(name) == 2 else name, n) for name, n in _top(conn, metrics.COUNTRY_PREFIX, day)],
        }
    discord.daily_summary(day, int(sum(per_node.values())), int(previous), {k: int(v) for k, v in per_node.items()},
                          top, len(template_store.get_pending_submissions()))


def maybe_background() -> None:
    discord.maybe_sync()
    if not discord.enabled():
        return
    cluster.every("health", 300, check_health)
    if not cluster.is_replica():
        cluster.every("daily-summary", 900, daily_summary_if_due)

