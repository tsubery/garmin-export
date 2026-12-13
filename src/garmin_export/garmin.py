"""Client for the Garmin Connect Personal API.

A Personal API key (created at connect.garmin.com/app/settings/personalApiToken)
is exchanged for a JWT bearer token valid for up to 24 hours. There are no
refresh tokens; a new one is minted from the key when needed.
"""

from __future__ import annotations

import base64
import json
import logging
import time
from typing import Any
from urllib.parse import urlencode

from .http import HttpError, Response, request
from .progress import NullProgress

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
TOKEN_REFRESH_MARGIN_SECONDS = 600


class GarminClient:
    def __init__(self, api_key: str, base_url: str = DEFAULT_BASE_URL, timeout: float = 60,
                 progress: NullProgress | None = None):
        assert api_key and api_key == api_key.strip(), "API key must be non-empty and trimmed"
        self._api_key = api_key
        self.progress = progress or NullProgress()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._token: str | None = None
        self._token_expires_at = 0.0

    def get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            return self._get(path, params, "application/json").json()
        except HttpError as e:
            # Treated as "no data" so one missing day doesn't abort a whole run.
            # A wrong path still surfaces: every day of that dataset comes back empty.
            if e.status == 404:
                return None
            raise

    def get_bytes(self, path: str) -> bytes:
        accept = "application/zip, application/x-zip-compressed, application/octet-stream"
        return self._get(path, None, accept).body

    def _get(self, path: str, params: dict[str, Any] | None, accept: str) -> Response:
        assert path.startswith("/"), f"API paths are absolute: {path!r}"
        url = self.base_url + path
        if params:
            url += "?" + urlencode(params, doseq=True)
        ok = False
        self.progress.request_started()
        try:
            try:
                response = self._authorized_get(url, accept, force_token=False)
            except HttpError as e:
                if e.status != 401:
                    raise
                log.info("Garmin rejected the access token; requesting a new one")
                response = self._authorized_get(url, accept, force_token=True)
            ok = True
            return response
        except HttpError as e:
            ok = e.status == 404  # "no data" for this day, see get_json
            raise
        finally:
            self.progress.request_finished(ok)

    def _authorized_get(self, url: str, accept: str, *, force_token: bool) -> Response:
        return request(
            "GET",
            url,
            headers={"Accept": accept},
            auth=f"Bearer {self._bearer(force_token)}",
            timeout=self.timeout,
        )

    def _bearer(self, force: bool) -> str:
        if self._token and not force and self._token_expires_at - time.time() > TOKEN_REFRESH_MARGIN_SECONDS:
            return self._token
        log.debug("Requesting Garmin access token")
        resp = request(
            "POST",
            self.base_url + TOKEN_PATH,
            headers={"Accept": "*/*"},
            auth=f"ApiKey {self._api_key}",
            data=b"",
            timeout=self.timeout,
        )
        self._token = resp.body.decode().strip()
        if self._token.count(".") != 2:
            log.warning("Garmin's token response doesn't look like a JWT (%d characters)", len(self._token))
        expiry = _jwt_expiry(self._token)
        if expiry is None:
            log.warning("Could not read the token expiry; assuming 23 hours")
        self._token_expires_at = expiry or time.time() + 23 * 3600
        expires = time.strftime("%Y-%m-%d %H:%M", time.localtime(self._token_expires_at))
        log.debug("Garmin token valid until %s", expires)
        return self._token


def _jwt_expiry(token: str) -> float | None:
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return float(claims["exp"])
    except (IndexError, KeyError, TypeError, ValueError):
        return None
