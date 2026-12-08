"""Admin accounts, kept on the primary. Other nodes forward admin calls to it.

Passwords are scrypt hashed. Sessions are signed tokens, so nothing per session is
stored, and bumping a user's version (new password, removal) logs them out everywhere.
"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import cluster

ROLES = ("owner", "admin", "reviewer")
# what each role can do. owner can do everything
PERMISSIONS = {
    "owner": {"stats", "review", "discord", "discord-edit", "accounts"},
    "admin": {"stats", "review", "discord"},
    "reviewer": {"review"},
}
SESSION_TTL = 7 * 24 * 3600
INVITE_TTL = 48 * 3600
MIN_PASSWORD = 10
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")
_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}
_DUMMY_SALT = b"\0" * 16


class AccountError(Exception):
    pass


def _path() -> Path:
    return Path(cluster.CLUSTER_STATE_DIR).parent / "admin-accounts.json"


def _load() -> Dict[str, Any]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("users", {})
    data.setdefault("invites", {})
    return data


@contextmanager
def _editing():
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(f"{path}.lock", "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _load()
        data.setdefault("secret", secrets.token_hex(32))
        yield data
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)


def _hash(password: str, salt: bytes) -> str:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, **_SCRYPT).hex()


def _now() -> int:
    return int(time.time())


def has_accounts() -> bool:
    return bool(_load()["users"])


def can(role: str, permission: str) -> bool:
    return permission in PERMISSIONS.get(role, set())


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def _unb64(text: str) -> str:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode("utf-8")


def _sign(secret: str, payload: str) -> str:
    return hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:40]


def _session(data: Dict[str, Any], name: str) -> str:
    user = data["users"][name]
    payload = f"{_b64(name)}.{user['version']}.{_now() + SESSION_TTL}"
    return f"s1.{payload}.{_sign(data['secret'], payload)}"


def verify_session(token: str) -> Optional[Dict[str, str]]:
    if not token or not token.startswith("s1."):
        return None
    try:
        _, encoded, version, expires, signature = token.split(".")
        name = _unb64(encoded)
    except ValueError:
        return None
    data = _load()
    secret = data.get("secret")
    if not secret or not hmac.compare_digest(signature, _sign(secret, f"{encoded}.{version}.{expires}")):
        return None
    user = data["users"].get(name)
    if not user or str(user.get("version")) != version or not expires.isdigit() or int(expires) < _now():
        return None
    return {"name": name, "role": user["role"]}


def login(name: str, password: str) -> Dict[str, Any]:
    name = (name or "").strip().lower()
    data = _load()
    user = data["users"].get(name)
    if not user:
        _hash(password or "", _DUMMY_SALT)
        raise AccountError("Wrong name or password.")
    if not hmac.compare_digest(_hash(password or "", bytes.fromhex(user["salt"])), user["hash"]):
        raise AccountError("Wrong name or password.")
    with _editing() as data:
        data["users"][name]["last_login"] = _now()
        token = _session(data, name)
    return {"token": token, "name": name, "role": user["role"]}


def _check_password(password: str) -> None:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        raise AccountError(f"Pick a password with at least {MIN_PASSWORD} characters.")
    if len(password) > 200:
        raise AccountError("That password is too long.")


def create_invite(name: str, role: str, by: str) -> Dict[str, Any]:
    name = (name or "").strip().lower()
    if not NAME_RE.match(name):
        raise AccountError("Names are 2 to 32 lowercase letters, numbers, - or _.")
    if role not in ROLES:
        raise AccountError("Unknown role.")
    token = secrets.token_urlsafe(24)
    with _editing() as data:
        reset = name in data["users"]
        data["invites"] = {key: value for key, value in data["invites"].items() if value["expires"] > _now() and value["name"] != name}
        data["invites"][hashlib.sha256(token.encode()).hexdigest()] = {
            "name": name, "role": data["users"][name]["role"] if reset else role,
            "expires": _now() + INVITE_TTL, "by": by, "reset": reset,
        }
    return {"token": token, "name": name, "reset": reset, "expires_in": INVITE_TTL}


def _find_invite(data: Dict[str, Any], token: str) -> Optional[Dict[str, Any]]:
    invite = data["invites"].get(hashlib.sha256((token or "").encode()).hexdigest())
    if not invite or invite["expires"] < _now():
        return None
    return invite


def invite_info(token: str) -> Dict[str, Any]:
    invite = _find_invite(_load(), token)
    if not invite:
        raise AccountError("This link expired or was already used. Ask for a new one.")
    return {"name": invite["name"], "role": invite["role"], "reset": invite["reset"]}


def accept_invite(token: str, password: str) -> Dict[str, Any]:
    _check_password(password)
    salt = secrets.token_bytes(16)
    hashed = _hash(password, salt)
    with _editing() as data:
        invite = _find_invite(data, token)
        if not invite:
            raise AccountError("This link expired or was already used. Ask for a new one.")
        del data["invites"][hashlib.sha256(token.encode()).hexdigest()]
        name = invite["name"]
        old = data["users"].get(name) or {}
        data["users"][name] = {
            "role": invite["role"],
            "salt": salt.hex(),
            "hash": hashed,
            "version": int(old.get("version", 0)) + 1,
            "created_at": old.get("created_at") or _now(),
            "created_by": old.get("created_by") or invite.get("by"),
            "last_login": _now(),
        }
        session = _session(data, name)
    return {"token": session, "name": name, "role": invite["role"], "reset": invite["reset"]}


def change_password(name: str, current: str, new: str) -> str:
    _check_password(new)
    login(name, current)
    salt = secrets.token_bytes(16)
    with _editing() as data:
        user = data["users"][name]
        user.update(salt=salt.hex(), hash=_hash(new, salt), version=int(user["version"]) + 1)
        return _session(data, name)


def list_accounts() -> Dict[str, Any]:
    data = _load()
    now = _now()
    return {
        "users": [
            {"name": name, "role": user["role"], "created_at": user.get("created_at"),
             "created_by": user.get("created_by"), "last_login": user.get("last_login")}
            for name, user in sorted(data["users"].items())
        ],
        "invites": [
            {"name": invite["name"], "role": invite["role"], "reset": invite["reset"], "expires": invite["expires"]}
            for invite in data["invites"].values() if invite["expires"] > now
        ],
    }


def _owners(data: Dict[str, Any]) -> List[str]:
    return [name for name, user in data["users"].items() if user["role"] == "owner"]


def set_role(name: str, role: str) -> None:
    if role not in ROLES:
        raise AccountError("Unknown role.")
    with _editing() as data:
        user = data["users"].get(name)
        if not user:
            raise AccountError("No such account.")
        if user["role"] == "owner" and role != "owner" and len(_owners(data)) == 1:
            raise AccountError("That's the last owner, make someone else owner first.")
        user["role"] = role


def remove(name: str) -> None:
    with _editing() as data:
        user = data["users"].get(name)
        if not user:
            data["invites"] = {key: value for key, value in data["invites"].items() if value["name"] != name}
            return
        if user["role"] == "owner" and len(_owners(data)) == 1:
            raise AccountError("That's the last owner, make someone else owner first.")
        del data["users"][name]
        data["invites"] = {key: value for key, value in data["invites"].items() if value["name"] != name}
