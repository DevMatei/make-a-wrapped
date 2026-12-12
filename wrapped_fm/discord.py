"""Discord webhook notifications. the url and who to ping are shared between nodes."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import requests

from . import cluster
from .config import DISCORD_MENTION, DISCORD_WEBHOOK_URL, NODE_ID, SITE_URL, redact

logger = logging.getLogger("wrapped_fm")

GREEN = 0x57F287
YELLOW = 0xFEE75C
RED = 0xED4245
BLUE = 0x5865F2
GREY = 0x99AAB5

MAX_PER_MINUTE = 20
SYNC_INTERVAL = 600
WEBHOOK_RE = re.compile(r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/webhooks/\d{5,30}/[\w-]{20,120}$")

_sent: deque = deque()
_sent_lock = threading.Lock()
_cached: Optional[Tuple[float, Dict[str, Any]]] = None


def _settings_path() -> Path:
    return Path(cluster.CLUSTER_STATE_DIR).parent / "discord.json"


def valid_url(url: str) -> bool:
    return bool(WEBHOOK_RE.match(url or ""))


def stored() -> Dict[str, Any]:
    global _cached
    now = time.time()
    if _cached and now - _cached[0] < 30:
        return _cached[1]
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    _cached = (now, data)
    return data


def _write(data: Dict[str, Any]) -> bool:
    global _cached
    path = _settings_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError as error:
        logger.warning("Could not save the discord settings: %s", error)
        return False
    _cached = (time.time(), data)
    return True


def parse_mention(raw: str) -> Optional[str]:
    """@here, @everyone and role ids (or <@&id>), anything else is refused."""
    tokens = [token for token in re.split(r"[\s,]+", raw or "") if token]
    clean = []
    for token in tokens[:6]:
        role = re.fullmatch(r"<@&(\d{5,25})>|(\d{5,25})", token)
        if token in ("@here", "@everyone"):
            clean.append(token)
        elif role:
            clean.append(f"<@&{role.group(1) or role.group(2)}>")
        else:
            return None
    return " ".join(dict.fromkeys(clean))


def save(url: Optional[str] = None, mention: Optional[str] = None, updated_at: Optional[float] = None) -> bool:
    if url and not valid_url(url):
        return False
    data = dict(stored())
    updated_at = updated_at if updated_at is not None else max(time.time(), float(data.get("updated_at") or 0) + 0.001)
    if updated_at <= float(data.get("updated_at") or 0):
        return False
    if url is not None:
        data["url"] = url
    if mention is not None:
        data["mention"] = mention
    data["updated_at"] = updated_at
    return _write(data)


def webhook_url() -> str:
    data = stored()
    return DISCORD_WEBHOOK_URL or data.get("url") or data.get("peer_env_url") or ""


def mention() -> str:
    data = stored()
    return data["mention"] if isinstance(data.get("mention"), str) else DISCORD_MENTION


def where_from() -> str:
    data = stored()
    if DISCORD_WEBHOOK_URL:
        return "env"
    if data.get("url"):
        return "admin page"
    if data.get("peer_env_url"):
        return "another node's env"
    return ""


def shared_settings() -> Dict[str, Any]:
    data = stored()
    return {
        "url": data.get("url", ""),
        "mention": data.get("mention"),
        "updated_at": data.get("updated_at", 0),
        "env_url": DISCORD_WEBHOOK_URL,
    }


def accept_from_peer(payload: Any) -> None:
    if not isinstance(payload, dict):
        return
    env_url = payload.get("env_url") or ""
    if isinstance(env_url, str) and valid_url(env_url) and env_url != stored().get("peer_env_url"):
        _write({**stored(), "peer_env_url": env_url})
    url = payload.get("url") or ""
    found = payload.get("mention")
    if not isinstance(url, str) or (url and not valid_url(url)):
        return
    if found is not None and (not isinstance(found, str) or parse_mention(found) != found):
        return
    try:
        updated_at = float(payload.get("updated_at") or 0)
    except (TypeError, ValueError):
        return
    if updated_at:
        save(url, found, updated_at)


def set_from_admin(url: Optional[str] = None, mention_text: Optional[str] = None) -> bool:
    if not save(url, mention_text):
        return False
    cluster.push_to_peers("/internal/discord", shared_settings())
    return True


def sync_from_peers() -> None:
    for base in cluster.peers():
        try:
            response = cluster.peer_get(base, "/internal/discord")
            if response.status_code == 200:
                accept_from_peer(response.json())
        except (requests.RequestException, ValueError):
            continue


def maybe_sync() -> None:
    if cluster.peers():
        cluster.every("discord-config", SYNC_INTERVAL, sync_from_peers)


def enabled() -> bool:
    return bool(webhook_url())


def _allowed() -> bool:
    now = time.time()
    with _sent_lock:
        while _sent and now - _sent[0] > 60:
            _sent.popleft()
        if len(_sent) >= MAX_PER_MINUTE:
            return False
        _sent.append(now)
        return True


def _cut(text: Any, limit: int) -> str:
    text = str(text if text is not None else "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def build(title: str, description: str = "", *, color: int = BLUE, ping: bool = False,
          fields: Sequence[Tuple[str, Any, bool]] = (), link: Optional[str] = None) -> Dict[str, Any]:
    embed: Dict[str, Any] = {
        "title": _cut(title, 250),
        "color": color,
        "footer": {"text": _cut(NODE_ID, 60)},
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if description:
        embed["description"] = _cut(description, 3500)
    if link:
        embed["url"] = link
    if fields:
        embed["fields"] = [
            {"name": _cut(name, 250), "value": _cut(value, 1000) or "-", "inline": inline}
            for name, value, inline in list(fields)[:20]
        ]
    payload: Dict[str, Any] = {"username": "make a wrapped", "embeds": [embed], "allowed_mentions": {"parse": []}}
    who = mention() if ping else ""
    if who:
        payload["content"] = who
        payload["allowed_mentions"] = {
            "parse": ["everyone"] if "@here" in who or "@everyone" in who else [],
            "roles": re.findall(r"<@&(\d+)>", who),
        }
    return payload


def _post(url: str, payload: Dict[str, Any]) -> Optional[int]:
    try:
        response = requests.post(url, json=payload, timeout=8)
        if response.status_code >= 400:
            logger.warning("Discord webhook answered %s", response.status_code)
        return response.status_code
    except requests.RequestException as error:
        logger.warning("Discord webhook failed: %s", error.__class__.__name__)
        return None


def notify(title: str, description: str = "", **kwargs) -> None:
    url = webhook_url()
    if not url or not _allowed():
        return
    payload = build(title, description, **kwargs)
    threading.Thread(target=_post, args=(url, payload), name="discord", daemon=True).start()


def send_test() -> Optional[int]:
    url = webhook_url()
    if not url:
        return None
    return _post(url, build("test from the admin page", f"webhooks work on {NODE_ID}", color=GREEN, ping=True,
                            link=admin_link()))


def admin_link(tab: str = "") -> str:
    return f"{SITE_URL}/admin" + (f"#{tab}" if tab else "")


def template_submitted(submission: Dict[str, Any], pending: int) -> None:
    template = submission.get("template") or {}
    creator = submission.get("creator") or {}
    notify(
        f"new template: {template.get('name') or 'untitled'}",
        _cut(submission.get("reason") or "", 500),
        color=BLUE,
        ping=True,
        fields=[
            ("by", creator.get("name") or "unknown", True),
            ("slug", template.get("slug") or "-", True),
            ("waiting", str(pending), True),
        ],
        link=admin_link("templates"),
    )


def template_reviewed(action: str, template: Dict[str, Any], creator: Dict[str, Any], note: str = "", reviewer: str = "") -> None:
    approved = action == "approve"
    notify(
        f"{'approved' if approved else 'rejected'}: {template.get('name') or template.get('slug') or 'untitled'}",
        note,
        color=GREEN if approved else GREY,
        fields=[("made by", creator.get("name") or "unknown", True), ("slug", template.get("slug") or "-", True),
                ("reviewed by", reviewer or "-", True)],
        link=f"{SITE_URL}/templates" if approved else admin_link("templates"),
    )


def cluster_changed(peer: str, problems: List[str], had_problems: bool) -> None:
    if problems:
        notify(f"cluster: {peer} needs a look", "\n".join(f"- {line}" for line in problems[:15]),
               color=YELLOW, ping=True, link=admin_link("nodes"))
    elif had_problems:
        notify(f"cluster: {peer} is fine again", color=GREEN, link=admin_link("nodes"))


def health_alert(kind: str, message: str, resolved: bool = False) -> None:
    notify(f"{'ok again' if resolved else 'heads up'}: {kind}", message,
           color=GREEN if resolved else RED, ping=not resolved, link=admin_link("nodes"))


def daily_summary(day: str, total: int, previous: int, per_node: Dict[str, int],
                  top: Dict[str, List[Tuple[str, int]]], pending: int) -> None:
    change = ""
    if previous:
        change = f" ({(total - previous) / previous * 100:+.0f}% vs the day before)"
    fields = [("per node", "\n".join(f"{name}: {count:,}" for name, count in per_node.items()) or "-", True)]
    for label, entries in top.items():
        if entries:
            fields.append((label, "\n".join(f"{name}: {count:,}" for name, count in entries), True))
    fields.append(("templates waiting", str(pending), True))
    notify(f"{day}: {total:,} wraps{change}", color=BLUE, fields=fields, link=admin_link("usage"))


class ErrorHandler(logging.Handler):
    """Sends logged errors, the same message at most once every 30 minutes."""

    QUIET_FOR = 1800

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self._seen: Dict[str, float] = {}
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        if not enabled():
            return
        try:
            message = record.getMessage()
            key = f"{record.name}:{message[:120]}"
            now = time.time()
            with self._lock:
                if now - self._seen.get(key, 0) < self.QUIET_FOR:
                    return
                self._seen[key] = now
                if len(self._seen) > 500:
                    self._seen = {k: v for k, v in self._seen.items() if now - v < self.QUIET_FOR}
            detail = message
            if record.exc_info and record.exc_info[1] is not None:
                error = record.exc_info[1]
                detail += f"\n`{error.__class__.__name__}: {_cut(error, 300)}`"
            notify(f"error on {NODE_ID}", _cut(redact(detail), 1500), color=RED, ping=True,
                   fields=[("where", record.name, True)])
        except Exception:
            pass


_handler: Optional[ErrorHandler] = None


def install_error_handler() -> None:
    global _handler
    if _handler is not None:
        return
    _handler = ErrorHandler()
    logging.getLogger("wrapped_fm").addHandler(_handler)
