"""Destinations for exported files: a local directory and/or a Homefolder tenant."""

from __future__ import annotations

import base64
import gzip
import json
import logging
import os
import tempfile
from pathlib import Path
from urllib.parse import quote

from .http import HttpError, request

log = logging.getLogger(__name__)

GZIP_THRESHOLD_BYTES = 64 * 1024
SOURCE_ID = "garmin-export"
DEFAULT_HOMEFOLDER_BASE = "https://homefolder.ai"
SETUP_REQUEST_NAME = "Garmin export"
# Operations for PUT /v1/documents: update replaces a record, create adds a new one.
GRANT_OPERATIONS = ["create", "update"]
MAX_SETUP_REQUEST_CHARS = 6000
# replaceRecord answers in openapi.json.
EXPECTED_STATUSES = {"created", "replaced", "unchanged", "finalized"}
# Our status for a final document that already holds different content.
KEPT_SEALED = "kept-sealed"


class LocalSink:
    def __init__(self, root: Path):
        self.root = root

    def __str__(self) -> str:
        return f"local:{self.root}"

    def put(self, folder: str, filename: str, data: bytes, content_type: str, final: bool = False) -> str:
        path = self.root / folder / filename
        assert path.resolve().is_relative_to(self.root.resolve()), f"{path} escapes {self.root}"
        if path.is_file() and path.read_bytes() == data:
            return "unchanged"
        path.parent.mkdir(parents=True, exist_ok=True)
        existed = path.exists()
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{filename}.")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return "replaced" if existed else "created"


def setup_link(base_origin: str, prefix: str, folders: list[str]) -> str:
    """Link where the owner approves a token for these topics. Approval is
    where Homefolder creates the topics, so the exporter never configures any.

    One exact grant per topic, rather than a subtree grant, so the request
    names every topic to create.
    """
    grants = [{"topic": topic_for(prefix, folder), "scope": "exact", "operations": GRANT_OPERATIONS}
              for folder in folders]
    payload = json.dumps({"name": SETUP_REQUEST_NAME, "grants": grants}, separators=(",", ":"))
    value = "template." + base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")
    if len(value) > MAX_SETUP_REQUEST_CHARS:
        raise ValueError(f"setup request is {len(value)} characters; Homefolder accepts {MAX_SETUP_REQUEST_CHARS}")
    return f"{base_origin.rstrip('/')}/dashboard/permissions/request?request={value}"


def topic_for(prefix: str, folder: str) -> str:
    prefix = prefix.strip("/")
    return f"{prefix}/{folder}" if prefix else folder


class HomefolderSink:
    """Writes named records via `PUT /v1/documents/{topic}/{filename}`.

    Topics are `<prefix>/<folder>` in records mode, so re-exporting a day
    replaces its file (last write wins). The topics and the token come from
    approving the setup link; problems with either point back to it.
    """

    def __init__(self, origin: str, token: str, prefix: str, setup_url: str, timeout: float = 60):
        self.origin = origin.rstrip("/")
        self.prefix = prefix.strip("/")
        self.setup_url = setup_url
        self._token = token
        self.timeout = timeout

    def __str__(self) -> str:
        return f"homefolder:{self.origin}/{self.prefix}"

    def put(self, folder: str, filename: str, data: bytes, content_type: str, final: bool = False) -> str:
        topic = topic_for(self.prefix, folder)
        url = f"{self.origin}/v1/documents/{_quote_topic(topic)}/{quote(filename, safe='')}"
        headers = {"Content-Type": content_type, "Source-Id": SOURCE_ID}
        if final:
            headers["Final"] = "true"
        body = data
        if len(data) > GZIP_THRESHOLD_BYTES:
            body = gzip.compress(data)
            headers["Content-Encoding"] = "gzip"
        try:
            resp = request("PUT", url, headers=headers, auth=f"Bearer {self._token}", data=body,
                           timeout=self.timeout)
        except HttpError as e:
            if e.status == 409:
                # Records topics without content dedup conflict only on a final document: Garmin
                # revised a day after it was sealed. The sealed version stays; the summary counts it.
                log.debug("%s/%s is final with other content; kept it", topic, filename)
                return KEPT_SEALED
            problem = {
                401: "The Homefolder token was rejected",
                403: f"The Homefolder token may not write '{topic}'",
                404: f"Homefolder has no topic '{topic}'",
            }.get(e.status)
            if problem is None:
                raise
            raise SystemExit(
                f"{problem} (HTTP {e.status}). Approve a token for all of garmin-export's topics at\n"
                f"  {self.setup_url}\nand set it as HOMEFOLDER_TOKEN."
            ) from None
        status = (resp.json() or {}).get("status", "ok")
        if status not in EXPECTED_STATUSES:
            # The filename names a day or an activity, so only the debug log has it.
            log.warning("Homefolder answered %r for a file in %s; expected one of %s",
                        status, topic, ", ".join(sorted(EXPECTED_STATUSES)))
            log.debug("Homefolder answered %r for %s/%s", status, topic, filename)
        return status


def _quote_topic(topic: str) -> str:
    # Each segment separately: nested topics keep their literal slashes.
    return "/".join(quote(segment, safe="") for segment in topic.split("/"))
