"""Compares this node with its peers: version, code and shared settings."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from dotenv import load_dotenv

load_dotenv()

from . import cluster, config, discord  # noqa: E402

logger = logging.getLogger("wrapped_fm")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CHECK_INTERVAL = 600
SHARED_SETTINGS = {
    "APP_STATS_API_CLIENTS": ("value", lambda: sorted(config.API_STATS_CLIENTS)),
    "SITE_URL": ("value", lambda: config.SITE_URL),
    "WRAPPED_COUNT_SINCE": ("value", lambda: config.WRAPPED_COUNT_SINCE),
    "LISTENBRAINZ_RANGE": ("value", lambda: config.LISTEN_RANGE),
    "APP_MAX_TOP_RESULTS": ("value", lambda: config.MAX_TOP_RESULTS),
    "COVER_ART_LOOKUP_LIMIT": ("value", lambda: config.COVER_ART_LOOKUP_LIMIT),
    "AVERAGE_TRACK_LENGTH_MINUTES": ("value", lambda: config.AVERAGE_TRACK_LENGTH_MINUTES),
    "AVERAGE_TRACK_SAMPLE_LIMIT": ("value", lambda: config.AVERAGE_TRACK_SAMPLE_LIMIT),
    "TEMP_ARTWORK_TTL_SECONDS": ("value", lambda: config.TEMP_ARTWORK_TTL_SECONDS),
    "TEMPLATE_ASSET_MAX_BYTES": ("value", lambda: config.TEMPLATE_ASSET_MAX_BYTES),
    "APP_RATE_LIMIT": ("value", lambda: config.DEFAULT_RATE_LIMIT),
    "APP_STATS_RATE_LIMIT": ("value", lambda: config.STATS_RATE_LIMIT),
    "APP_IMAGE_RATE_LIMIT": ("value", lambda: config.IMAGE_RATE_LIMIT),
    "APP_ARTWORK_RATE_LIMIT": ("value", lambda: config.ARTWORK_RATE_LIMIT),
    "APP_CATALOG_RATE_LIMIT": ("value", lambda: config.CATALOG_RATE_LIMIT),
    "APP_PREVIEW_RATE_LIMIT": ("value", lambda: config.PREVIEW_RATE_LIMIT),
    "LASTFM_BURST": ("value", lambda: config.LASTFM_BURST),
    "LASTFM_MIN_INTERVAL": ("value", lambda: config.LASTFM_MIN_INTERVAL),
    "LISTENBRAINZ_API": ("value", lambda: config.LISTENBRAINZ_API),
    "LASTFM_API": ("value", lambda: config.LASTFM_API),
    "LIBREFM_API": ("value", lambda: config.LIBREFM_API),
    "SONOSPHERE_API": ("value", lambda: config.SONOSPHERE_API),
    "ROCKSKY_API": ("value", lambda: config.ROCKSKY_API),
    "MUSICBRAINZ_API": ("value", lambda: config.MUSICBRAINZ_API),
    "COVER_ART_API": ("value", lambda: config.COVER_ART_API),
    "NAVIDROME_AUTH_MODE": ("value", lambda: config.NAVIDROME_AUTH_MODE),
    "NAVIDROME_URL": ("value", lambda: config.NAVIDROME_URL),
    "TURNSTILE_SITE_KEY": ("value", lambda: config.TURNSTILE_SITE_KEY or ""),
    "TURNSTILE_SECRET_KEY": ("secret", lambda: config.TURNSTILE_SECRET_KEY or ""),
    "TEMPLATE_REVIEW_KEY": ("secret", lambda: config.TEMPLATE_REVIEW_KEY or ""),
    "LASTFM_API_KEY": ("present", lambda: config.LASTFM_API_KEY or ""),
    "LIBREFM_API_KEY": ("present", lambda: config.LIBREFM_API_KEY or ""),
    "LISTENBRAINZ_TOKEN": ("present", lambda: config.LISTENBRAINZ_TOKEN),
    "DISCORD_WEBHOOK_URL": ("present", lambda: config.DISCORD_WEBHOOK_URL),
}
CODE_GLOBS = ("wrapped_fm/*.py", "scripts/*.mjs", "static/js/*.js", "static/js/*/*.js", "static/templates/*.json")


def _secret_digest(value: str) -> str:
    if not value:
        return ""
    return hashlib.sha256(f"{cluster.CLUSTER_SECRET}:{value}".encode("utf-8")).hexdigest()[:16]


@lru_cache(maxsize=1)
def code_fingerprint() -> str:
    digest = hashlib.sha256()
    for pattern in CODE_GLOBS:
        for path in sorted(PROJECT_ROOT.glob(pattern)):
            digest.update(str(path.relative_to(PROJECT_ROOT)).encode("utf-8"))
            digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


@lru_cache(maxsize=1)
def app_version() -> str:
    version = os.getenv("APP_VERSION", "").strip()
    if version:
        return version
    try:
        result = subprocess.run(
            ["git", "describe", "--tags", "--always", "--dirty"],
            cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=5, check=False,
        )
        return result.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def profile() -> Dict[str, Any]:
    settings = {}
    for name, (mode, read) in SHARED_SETTINGS.items():
        value = read()
        if mode == "secret":
            value = _secret_digest(str(value))
        elif mode == "present":
            value = bool(value)
        settings[name] = value
    return {
        "node": cluster.NODE_ID,
        "version": app_version(),
        "code": code_fingerprint(),
        "role": "replica" if cluster.is_replica() else "primary",
        "primary": cluster.CLUSTER_PRIMARY,
        "settings": settings,
    }


def compare(local: Dict[str, Any], remote: Dict[str, Any]) -> List[str]:
    here, there = local.get("node", "this node"), remote.get("node", "peer")
    problems = []
    if local.get("version") != remote.get("version"):
        problems.append(f"version: {here} runs {local.get('version')}, {there} runs {remote.get('version')}")
    elif local.get("code") != remote.get("code"):
        problems.append(f"code: same version but the files differ ({here} {local.get('code')}, {there} {remote.get('code')})")
    if local.get("role") == "primary" and remote.get("role") == "primary":
        problems.append(f"both {here} and {there} act as primary, set CLUSTER_PRIMARY on the replica")
    if local.get("role") == "replica" and remote.get("role") == "replica" and local.get("primary") != remote.get("primary"):
        problems.append(f"CLUSTER_PRIMARY differs: {here} uses {local.get('primary')}, {there} uses {remote.get('primary')}")
    mine, theirs = local.get("settings") or {}, remote.get("settings") or {}
    for name, (mode, _) in SHARED_SETTINGS.items():
        if name not in theirs:
            continue
        a, b = mine.get(name), theirs.get(name)
        if a == b:
            continue
        if mode == "value":
            problems.append(f"{name}: {here}={_show(a)}, {there}={_show(b)}")
        elif mode == "present":
            problems.append(f"{name}: set on {here if a else there}, missing on {there if a else here}")
        else:
            problems.append(f"{name}: differs between {here} and {there}")
    return problems


def _show(value: Any) -> str:
    if isinstance(value, list):
        return ",".join(map(str, value)) or "(empty)"
    return str(value) if value not in ("", None) else "(empty)"


def check_peer(base: str, local: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    local = local or profile()
    result: Dict[str, Any] = {"peer": base, "ok": False, "problems": []}
    try:
        response = cluster.peer_get(base, "/internal/cluster/profile", allow_down=True)
    except requests.RequestException as error:
        result["problems"].append(f"can't reach {base}: {error.__class__.__name__}")
        return result
    if response.status_code == 404:
        try:
            counters = cluster.peer_get(base, "/internal/counters", allow_down=True).status_code
        except requests.RequestException:
            counters = None
        if counters == 200:
            result["problems"].append(f"{base} runs an older version without the cluster check, update it")
        else:
            result["problems"].append(f"{base} turned the secret down, CLUSTER_SECRET probably differs")
        return result
    try:
        response.raise_for_status()
        remote = response.json()
    except (requests.RequestException, ValueError):
        result["problems"].append(f"{base} answered {response.status_code}, not a profile")
        return result
    result["node"] = remote.get("node")
    result["problems"] = compare(local, remote)
    result["ok"] = not result["problems"]
    return result


def check_all() -> List[Dict[str, Any]]:
    local = profile()
    return [check_peer(base, local) for base in cluster.peers()]


def _background_check() -> None:
    path = Path(cluster.CLUSTER_STATE_DIR) / "check.json"
    try:
        before = {r["peer"]: r.get("problems", []) for r in json.loads(path.read_text(encoding="utf-8"))["results"]}
    except (OSError, ValueError, KeyError, TypeError):
        before = {}
    results = check_all()
    for result in results:
        previous = before.get(result["peer"])
        if previous == result["problems"]:
            continue
        label = result.get("node") or result["peer"]
        if result["problems"]:
            logger.warning("Cluster check against %s:\n  %s", result["peer"], "\n  ".join(result["problems"]))
        else:
            logger.info("Cluster check against %s: all good", result["peer"])
        discord.cluster_changed(label, result["problems"], bool(previous))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"checked_at": int(time.time()), "results": results}, indent=2), encoding="utf-8")
    except OSError:
        pass


def maybe_check() -> None:
    if cluster.peers():
        cluster.every("cluster-check", CHECK_INTERVAL, _background_check)


def main() -> int:
    if not cluster.enabled():
        print("cluster mode is off here (CLUSTER_SECRET and CLUSTER_PEERS or CLUSTER_PRIMARY not set)")
        return 1
    local = profile()
    print(f"{local['node']}: {local['role']}, version {local['version']}, code {local['code']}")
    failed = False
    for result in check_all():
        label = result.get("node") or result["peer"]
        if result["ok"]:
            print(f"  {label}: matches")
            continue
        failed = True
        print(f"  {label}:")
        for problem in result["problems"]:
            print(f"    - {problem}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
