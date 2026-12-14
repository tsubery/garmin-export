"""Minimal urllib wrapper that retries transient failures."""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from email.message import Message
from typing import Any
from urllib.parse import urlsplit

from . import __version__

log = logging.getLogger(__name__)

USER_AGENT = f"garmin-export/{__version__}"
RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_RETRY_AFTER_SECONDS = 300


class HttpError(Exception):
    def __init__(self, status: int, method: str, url: str, body: str):
        self.status = status
        self.method = method
        self.url = url
        self.body = body
        super().__init__(f"{method} {url} -> HTTP {status}: {body[:500]}")


@dataclass
class Response:
    status: int
    headers: Message
    body: bytes

    def json(self) -> Any:
        if not self.body.strip():
            return None
        return json.loads(self.body)


def request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    auth: str | None = None,
    data: bytes | None = None,
    timeout: float = 60,
    retries: int = 4,
) -> Response:
    assert url.startswith(("https://", "http://")), f"absolute URL expected: {url!r}"
    assert not any(k.lower() == "authorization" for k in headers or {}), "pass credentials as auth="
    all_headers = {"User-Agent": USER_AGENT, **(headers or {})}
    for attempt in range(retries + 1):
        started = time.monotonic()
        req = urllib.request.Request(url, data=data, headers=all_headers, method=method)
        if auth:
            # Unredirected, so the token is not forwarded if a download redirects
            # to a storage host (which would reject a second auth mechanism).
            req.add_unredirected_header("Authorization", auth)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                response = Response(resp.status, resp.headers, resp.read())
            # URLs carry no credentials (those go in the Authorization header), so they are safe to log.
            log.debug("%s %s -> %d, %s, %.2fs", method, url, response.status, _size(len(response.body)),
                      time.monotonic() - started)
            return response
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            log.debug("%s %s -> %d, %.2fs: %s", method, url, e.code, time.monotonic() - started, body[:200])
            if e.code not in RETRY_STATUSES or attempt == retries:
                raise HttpError(e.code, method, url, body) from None
            delay = _retry_after(e.headers) or 2**attempt
            reason = f"HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt == retries:
                raise
            delay = 2**attempt
            reason = str(e)
        # Host only: activity URLs carry activity ids (see Exporter.verbose).
        log.warning("%s to %s failed (%s); retrying in %ss", method, urlsplit(url).netloc, reason, delay)
        log.debug("retrying %s %s", method, url)
        time.sleep(delay)
    raise AssertionError("unreachable")


def _size(n: int) -> str:
    return f"{n} B" if n < 1024 else f"{n / 1024:.1f} KiB"


def _retry_after(headers: Message) -> int | None:
    value = headers.get("Retry-After", "")
    if not value.strip().isdigit():
        return None
    return min(max(int(value), 1), MAX_RETRY_AFTER_SECONDS)
