"""Writes schemas/: the manifest and a JSON Schema (draft 2020-12) for every JSON file kind.

    PYTHONPATH=src python3 tools/generate_schemas.py          # rewrite schemas/
    PYTHONPATH=src python3 tools/generate_schemas.py --check  # exit 1 if schemas/ is stale

Schemas come from Garmin's Personal API spec (docs/garmin-personal-openapi.json, OpenAPI 3.0).
They describe, they don't police: files hold Garmin's responses untouched, and real responses
carry nulls and values the spec doesn't promise. So the conversion keeps types, formats and
descriptions, adds null to every type, and drops what the spec gets wrong or might tighten:
`pattern` (Garmin puts example values there), `required`, `enum`, `minimum`/`maximum`, `example`.
References are local (`#/$defs/...`), as Homefolder folder schemas require.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any

from garmin_export.datasets import DATASETS, SNAPSHOTS
from garmin_export.manifest import manifest

log = logging.getLogger("generate_schemas")

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "docs" / "garmin-personal-openapi.json"
OUT = ROOT / "schemas"
MANIFEST_SCHEMA = OUT / "manifest.schema.json"
DIALECT = "https://json-schema.org/draft/2020-12/schema"
# exclusiveMinimum/Maximum are booleans in OpenAPI 3.0 and numbers in 2020-12.
DROPPED = {"pattern", "required", "enum", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
           "example", "readOnly", "xml"}
# Java value classes the spec describes by their fields; the JSON holds a string ("2026-03-01") or a number.
VALUE_TYPES = {"ConnectDate", "ConnectTimestamp", "LocalTime"}
ACTIVITY_DETAIL = "/activity-service/activity/{}"
ACTIVITY_SEARCH = "/activitylist-service/activities/search/activities"
ACTIVITY_WORKOUTS = "/activity-service/activity/{}/workouts"


def normalize(path: str) -> str:
    """`/hrv-service/hrv/daily/{start}/{end}` and `/hrv-service/hrv/daily/{fromDate}/{toDate}` match."""
    return re.sub(r"\{[^}]*\}", "{}", path)


class Converter:
    def __init__(self, spec: dict[str, Any]):
        assert spec.get("openapi", "").startswith("3.0"), f"expected OpenAPI 3.0, got {spec.get('openapi')!r}"
        self.components: dict[str, Any] = spec["components"]["schemas"]
        self.responses: dict[str, Any] = {}
        for path, ops in spec["paths"].items():
            content = ops["get"]["responses"]["200"].get("content", {})
            if "application/json" in content:
                self.responses[normalize(path)] = content["application/json"]["schema"]
        log.debug("spec: %d JSON responses, %d component schemas", len(self.responses), len(self.components))

    def response(self, path: str) -> Any:
        key = normalize(path)
        assert key in self.responses, f"{path} has no JSON response in the spec"
        return self.responses[key]

    def resolve(self, schema: Any) -> Any:
        """Follows a top-level $ref, so `unwrap` and `items` can be read from the target."""
        while isinstance(schema, dict) and "$ref" in schema:
            schema = self.components[schema["$ref"].rsplit("/", 1)[-1]]
        return schema

    def convert(self, schema: Any) -> Any:
        if isinstance(schema, list):
            return [self.convert(s) for s in schema]
        if not isinstance(schema, dict):
            return schema
        out: dict[str, Any] = {}
        for key, value in schema.items():
            if key in DROPPED or key == "nullable":
                continue
            if key == "$ref":
                out[key] = "#/$defs/" + value.rsplit("/", 1)[-1]
            elif key == "properties":
                out[key] = {name: self.convert(sub) for name, sub in value.items()}
            else:
                out[key] = self.convert(value)
        if out.get("type") == "object" and not out.get("properties") and "additionalProperties" not in out \
                and "allOf" not in out:
            # A Java Object: any JSON value (the intraday arrays hold numbers and strings).
            return {k: v for k, v in out.items() if k != "type"}
        if isinstance(out.get("type"), str):
            out["type"] = [out["type"], "null"]
        return out

    def component(self, name: str) -> Any:
        converted = self.convert(self.components[name])
        if name in VALUE_TYPES:
            fields = {k: v for k, v in converted.items() if k not in ("description",)}
            return {"description": converted.get("description", f"Garmin {name}, serialized as a string or number"),
                    "anyOf": [{"type": ["string", "number", "null"]}, fields]}
        return converted

    def document(self, title: str, description: str, body: Any) -> dict[str, Any]:
        """A standalone schema: `body` plus every component it references, transitively, under $defs."""
        body = self.convert(body)
        defs: dict[str, Any] = {}
        pending = _refs(body)
        while pending:
            name = pending.pop()
            if name in defs:
                continue
            assert name in self.components, f"dangling reference {name}"
            defs[name] = self.component(name)
            pending |= _refs(defs[name]) - set(defs)
        doc: dict[str, Any] = {"$schema": DIALECT, "title": title, "description": description}
        doc.update(body)
        if defs:
            doc["$defs"] = dict(sorted(defs.items()))
        assert not _refs(doc) - set(defs), f"{title}: unresolved references"
        return doc


def _refs(schema: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(schema, dict):
        ref = schema.get("$ref")
        if isinstance(ref, str):
            assert ref.startswith("#/$defs/"), f"non-local reference {ref}"
            found.add(ref[len("#/$defs/"):])
        for value in schema.values():
            found |= _refs(value)
    elif isinstance(schema, list):
        for value in schema:
            found |= _refs(value)
    return found


def day_item(conv: Converter, ds: Any) -> Any:
    """What one day file holds: the response itself for per-day endpoints, else the items of that day."""
    response = conv.response(ds.path)
    if ds.per_day:
        return response
    container = conv.resolve(response)
    if ds.unwrap:
        assert ds.unwrap in container.get("properties", {}), f"{ds.name}: no {ds.unwrap} in response"
        container = conv.resolve(container["properties"][ds.unwrap])
    assert container.get("type") == "array", f"{ds.name}: range response is not a list"
    item = container["items"]
    # Wrappers built here use a list `type`, which convert() leaves alone: a day file is never null.
    if ds.multi:
        return {"type": ["array"], "items": item}
    # split_by_day stores a lone item as itself and several as a list.
    return {"anyOf": [item, {"type": ["array"], "items": item}]}


def build() -> dict[str, Any]:
    """Every file under schemas/ (except manifest.schema.json, which is hand-written), by name."""
    conv = Converter(json.loads(SPEC.read_text()))
    m = manifest()
    by_id = {e["id"]: e for e in m["datasets"]}
    files: dict[str, Any] = {"datasets.json": m}

    def add(entry_id: str, body: Any) -> None:
        entry = by_id[entry_id]
        assert entry["schema"] and entry["schema"] not in files, entry_id
        files[entry["schema"]] = conv.document(f"garmin-export {entry_id}", entry["description"], body)

    for ds in DATASETS:
        add(ds.name, day_item(conv, ds))
    # Details, or the search summary when details come back empty (Exporter._export_activity_part).
    summary = conv.resolve(conv.response(ACTIVITY_SEARCH))["items"]
    add("activities", {"anyOf": [conv.response(ACTIVITY_DETAIL), summary]})
    add("activity-workouts", conv.response(ACTIVITY_WORKOUTS))
    for _folder, stem, path in SNAPSHOTS:
        add(f"profile/{stem}", conv.response(path))
    missing = [e["id"] for e in m["datasets"] if e["schema"] and e["schema"] not in files]
    assert not missing, f"manifest entries without a generated schema: {missing}"
    return files


def files() -> dict[str, Any]:
    return build()


def render(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def stale(files: dict[str, Any]) -> list[str]:
    """Names under schemas/ that differ from `files`, are missing, or are left over."""
    expected = {name: render(value) for name, value in files.items()}
    present = {p.name for p in OUT.glob("*.json")} - {MANIFEST_SCHEMA.name}
    problems = [n for n, text in expected.items() if not (OUT / n).exists() or (OUT / n).read_text() != text]
    return sorted(problems + [n for n in present - set(expected)])


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="report stale files instead of writing")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s")
    files = build()
    if args.check:
        problems = stale(files)
        for name in problems:
            log.error("schemas/%s is stale; run tools/generate_schemas.py", name)
        return 1 if problems else 0
    OUT.mkdir(exist_ok=True)
    for name in set(stale(files)) - set(files):
        log.info("removing schemas/%s", name)
        (OUT / name).unlink()
    for name, value in sorted(files.items()):
        (OUT / name).write_text(render(value))
        log.debug("wrote schemas/%s", name)
    log.info("wrote %d files to schemas/", len(files))
    return 0


if __name__ == "__main__":
    sys.exit(main())
