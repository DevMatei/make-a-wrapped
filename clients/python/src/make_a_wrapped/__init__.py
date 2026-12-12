"""client for the make a wrapped api. no dependencies."""

from __future__ import annotations

import base64
import email.utils
import json
import random
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Union

__all__ = ["MakeAWrapped", "Poster", "WrappedError", "build_request", "DEFAULT_BASE_URL"]
__version__ = "1.0.0"

DEFAULT_BASE_URL = "https://wrapped.devmatei.com/api/v1"
RETRY_STATUSES = {429, 503}
MAX_WAIT = 30.0

Range = Union[str, Dict[str, Any]]


class WrappedError(Exception):
    """anything that went wrong. message is safe to show users, hint is for you."""

    def __init__(self, message: str, *, status: int = 0, code: str = "network_error",
                 hint: str = "", docs: str = "", retry_after: Optional[float] = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.hint = hint
        self.docs = docs
        self.retry_after = retry_after

    def __str__(self) -> str:
        return f"{self.message} ({self.code}). {self.hint}".rstrip(". ") if self.hint else f"{self.message} ({self.code})"


@dataclass
class Poster:
    data: bytes
    content_type: str

    @property
    def format(self) -> str:
        return "svg" if "svg" in self.content_type else "png"

    def save(self, path) -> None:
        with open(path, "wb") as handle:
            handle.write(self.data)

    def base64(self) -> str:
        return base64.b64encode(self.data).decode("ascii")

    def data_url(self) -> str:
        return f"data:{self.content_type};base64,{self.base64()}"


def build_request(*, provider: Optional[str] = None, username: Optional[str] = None, range: Optional[Range] = None,
                  limit: Optional[int] = None, data: Optional[dict] = None, template: Optional[str] = None,
                  format: Optional[str] = None, artwork: Optional[dict] = None) -> dict:
    has_provider = provider is not None or username is not None
    if has_provider == (data is not None):
        raise ValueError("pass provider and username, or data, not both")
    body: Dict[str, Any] = {}
    if has_provider:
        if not provider or not username:
            raise ValueError("provider and username go together")
        source: Dict[str, Any] = {"type": "provider", "provider": provider, "username": username}
        if range is not None:
            source["range"] = {"preset": range} if isinstance(range, str) else range
        if limit is not None:
            source["limit"] = limit
        body["source"] = source
    else:
        if range is not None or limit is not None:
            raise ValueError("range and limit only work with a provider")
        body["data"] = data
    if template is not None:
        body["template"] = template
    if format is not None:
        body["format"] = format
    if artwork is not None:
        body["artwork"] = artwork
    return body


def _retry_after(headers) -> Optional[float]:
    value = headers.get("Retry-After") if headers else None
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        parsed = email.utils.parsedate_to_datetime(value)
        return max(0.0, parsed.timestamp() - time.time()) if parsed else None


def _error_from(status: int, headers, raw: bytes) -> WrappedError:
    try:
        body = json.loads(raw.decode("utf-8")).get("error") or {}
    except (ValueError, AttributeError):
        body = {}
    return WrappedError(
        body.get("message") or f"request failed with {status}",
        status=status,
        code=body.get("code") or f"http_{status}",
        hint=body.get("hint", ""),
        docs=body.get("docs", ""),
        retry_after=_retry_after(headers),
    )


def _multipart(payload: dict, artwork: bytes) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="payload"\r\nContent-Type: application/json\r\n\r\n'.encode(),
        json.dumps(payload).encode("utf-8"),
        f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="artwork"; filename="artwork"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n".encode(),
        artwork,
        f"\r\n--{boundary}--\r\n".encode(),
    ]
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


class MakeAWrapped:
    def __init__(self, client: str, *, base_url: str = DEFAULT_BASE_URL, retries: int = 3, timeout: float = 60.0,
                 opener: Optional[Callable] = None, sleep: Callable[[float], None] = time.sleep):
        if not client or not isinstance(client, str):
            raise ValueError('pass your app id as client, e.g. MakeAWrapped("my-app")')
        self.client = client
        self.base_url = base_url.rstrip("/")
        self.retries = retries
        self.timeout = timeout
        self._open = opener or urllib.request.urlopen
        self._sleep = sleep
        self._etags: Dict[str, tuple[str, Any]] = {}

    def _backoff(self, attempt: int, server_wait: Optional[float]) -> float:
        base = server_wait if server_wait is not None else 2 ** attempt
        return min(MAX_WAIT, base) + random.random() * 0.5

    def _request(self, path: str, *, method: str = "GET", body: Optional[bytes] = None,
                 headers: Optional[dict] = None) -> tuple[int, Any, bytes]:
        url = f"{self.base_url}{path}"
        all_headers = {"X-Wrapped-Client": self.client, "User-Agent": f"make-a-wrapped-python/{__version__}",
                       **(headers or {})}
        attempt = 0
        while True:
            request = urllib.request.Request(url, data=body, headers=all_headers, method=method)
            try:
                with self._open(request, timeout=self.timeout) as response:
                    return response.status, response.headers, response.read()
            except urllib.error.HTTPError as error:
                raw = error.read()
                if error.code == 304:
                    return 304, error.headers, raw
                if error.code not in RETRY_STATUSES or attempt >= self.retries:
                    raise _error_from(error.code, error.headers, raw) from None
                wait = self._backoff(attempt, _retry_after(error.headers))
            except (socket.timeout, TimeoutError):
                raise WrappedError("the request timed out", code="timeout") from None
            except urllib.error.URLError as error:
                if isinstance(error.reason, (socket.timeout, TimeoutError)):
                    raise WrappedError("the request timed out", code="timeout") from None
                if attempt >= self.retries:
                    raise WrappedError(f"couldn't reach {self.base_url}: {error.reason}",
                                       hint="check the network and the base_url.") from None
                wait = self._backoff(attempt, None)
            self._sleep(wait)
            attempt += 1

    def wrapped(self, *, artwork_file: Optional[bytes] = None, **options) -> Poster:
        """render a poster. pass provider + username (+ range, limit), or data. returns a Poster."""
        payload = build_request(**options)
        if artwork_file is not None:
            if hasattr(artwork_file, "read"):
                artwork_file = artwork_file.read()
            body, content_type = _multipart(payload, artwork_file)
        else:
            body, content_type = json.dumps(payload).encode("utf-8"), "application/json"
        _, headers, raw = self._request("/wrapped", method="POST", body=body, headers={"Content-Type": content_type})
        return Poster(raw, headers.get("Content-Type", "image/png"))

    def _get_json(self, path: str) -> Any:
        cached = self._etags.get(path)
        headers = {"If-None-Match": cached[0]} if cached else {}
        status, response_headers, raw = self._request(path, headers=headers)
        if status == 304 and cached:
            return cached[1]
        body = json.loads(raw.decode("utf-8"))
        etag = response_headers.get("ETag")
        if etag:
            self._etags[path] = (etag, body)
        return body

    def templates(self, **query) -> Any:
        params = {key: str(value).lower() if isinstance(value, bool) else value
                  for key, value in query.items() if value is not None}
        qs = urllib.parse.urlencode(params)
        return self._get_json("/templates" + (f"?{qs}" if qs else ""))

    def template(self, slug: str) -> Any:
        return self._get_json(f"/templates/{urllib.parse.quote(slug, safe='')}")

    def preview_url(self, slug: str, size: str = "md") -> str:
        return f"{self.base_url}/templates/{urllib.parse.quote(slug, safe='')}/preview.png?size={size}"
