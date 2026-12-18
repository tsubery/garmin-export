"""The export manifest: every kind of file garmin-export writes, for readers that don't run code.

`schemas/datasets.json` is this manifest as committed JSON; `garmin-export datasets --json`
prints it and tests/test_schemas.py fails when the two differ. Schemas for the JSON files are
in `schemas/`, generated from docs/garmin-personal-openapi.json by tools/generate_schemas.py.
The manifest format itself is described by schemas/manifest.schema.json.
"""

from __future__ import annotations

import re
from typing import Any

from .datasets import ACTIVITY_KINDS, DATASETS, FILE_PREFIX, SNAPSHOTS

MANIFEST_VERSION = 1
SOURCE = FILE_PREFIX.rstrip(".")
DEFAULT_HOMEFOLDER_PREFIX = "fitness"

_DAY = r"\d{4}-\d{2}-\d{2}"
_SRC = re.escape(SOURCE)
DAY_REGEX = rf"^{_SRC}\.{_DAY}\.json$"
ACTIVITY_JSON_REGEX = rf"^{_SRC}\.{_DAY}_\d+\.json$"
# Several files in one download get _1, _2, ... after the activity id; the extension comes from the archive.
ACTIVITY_FILE_REGEX = rf"^{_SRC}\.{_DAY}_\d+(_\d+)?\.[a-z0-9]+$"

# When a file of each kind becomes final (immutable) at destinations that support it (Homefolder), in `sync`.
FINAL_WHEN_SETTLED = "when_settled"
FINAL_ON_WRITE = "on_write"
FINAL_NEVER = "never"


def _entry(**fields: Any) -> dict[str, Any]:
    entry = {
        "id": fields["id"],
        "selection": fields.get("selection", fields["id"]),
        "folder": fields.get("folder", fields["id"]),
        "direction": "output",
        "kind": fields["kind"],
        "description": fields["description"],
        "media_type": fields.get("media_type", "application/json"),
        "filename_pattern": fields["filename_pattern"],
        "filename_regex": fields["filename_regex"],
        "example_filename": fields["example_filename"],
        "final": fields["final"],
        "schema": fields.get("schema"),
    }
    assert re.fullmatch(entry["filename_regex"], entry["example_filename"]), entry["id"]
    assert entry["media_type"] != "application/json" or entry["schema"], f"{entry['id']}: JSON needs a schema"
    return entry


def manifest() -> dict[str, Any]:
    entries = [
        _entry(id=ds.name, kind="daily", description=ds.description,
               filename_pattern="{source}.{date:YYYY-MM-DD}.json", filename_regex=DAY_REGEX,
               example_filename=f"{FILE_PREFIX}2026-12-10.json", final=FINAL_WHEN_SETTLED,
               schema=f"{ds.name}.schema.json")
        for ds in DATASETS
    ]
    activities, workouts, files = ACTIVITY_KINDS
    entries += [
        _entry(id=activities, kind="entity", description="Activity details, one JSON per activity, dated by its "
               "local start; the search summary when details are unavailable",
               filename_pattern="{source}.{date:YYYY-MM-DD}_{activity_id}.json", filename_regex=ACTIVITY_JSON_REGEX,
               example_filename=f"{FILE_PREFIX}2026-12-10_21876543210.json", final=FINAL_WHEN_SETTLED,
               schema=f"{activities}.schema.json"),
        _entry(id=workouts, kind="entity", description="Workouts followed during an activity, only when there are any",
               filename_pattern="{source}.{date:YYYY-MM-DD}_{activity_id}.json", filename_regex=ACTIVITY_JSON_REGEX,
               example_filename=f"{FILE_PREFIX}2026-12-10_21876543210.json", final=FINAL_WHEN_SETTLED,
               schema=f"{workouts}.schema.json"),
        _entry(id=files, kind="original", description="The original activity upload (usually .fit), unpacked from "
               "Garmin's zip; .bin when the download is not a zip",
               media_type="application/octet-stream",
               filename_pattern="{source}.{date:YYYY-MM-DD}_{activity_id}.{ext}", filename_regex=ACTIVITY_FILE_REGEX,
               example_filename=f"{FILE_PREFIX}2026-12-10_21876543210.fit", final=FINAL_ON_WRITE),
    ]
    entries += [
        _entry(id=f"profile/{stem}", selection="profile", folder=folder, kind="snapshot",
               description=f"Current {stem.replace('-', ' ')}, overwritten on every run",
               filename_pattern=f"{{source}}.{stem}.json", filename_regex=rf"^{_SRC}\.{re.escape(stem)}\.json$",
               example_filename=f"{FILE_PREFIX}{stem}.json", final=FINAL_NEVER,
               schema=f"profile.{stem}.schema.json")
        for folder, stem, _path in SNAPSHOTS
    ]
    ids = [e["id"] for e in entries]
    assert len(ids) == len(set(ids)), "manifest ids must be unique"
    return {
        "manifest_version": MANIFEST_VERSION,
        "exporter": "garmin-export",
        "source": SOURCE,
        "description": "Garmin Connect data from Garmin's Personal API, split into one file per day, activity or "
                       "profile document. JSON contents are the API's responses as returned.",
        "homefolder": {"default_prefix": DEFAULT_HOMEFOLDER_PREFIX,
                       "folder_template": "{prefix}/{folder}"},
        "local": {"folder_template": "{out}/{folder}"},
        "final_values": {
            FINAL_NEVER: "always provisional; rewritten on every run",
            FINAL_ON_WRITE: "final (immutable) as soon as it is written",
            FINAL_WHEN_SETTLED: "final once the day is --seal-after-days old and the device has synced since the "
                                "day ended (sync only)",
        },
        "datasets": entries,
    }
