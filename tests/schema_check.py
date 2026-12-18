"""Checks an exporter's committed schemas/ against its code and against the files a run wrote.

This file is identical in every exporter repository; change it everywhere or nowhere.
It needs the test extra (`pip install -e '.[test]'`) for jsonschema.
"""

from __future__ import annotations

import json
import logging
import re
import unittest
from collections.abc import Mapping
from pathlib import Path
from typing import Any

try:
    from jsonschema import Draft202012Validator, FormatChecker
except ImportError as e:  # pragma: no cover - only without the test extra
    raise ImportError("schema tests need jsonschema: pip install -e '.[test]'") from e

log = logging.getLogger(__name__)

SCHEMAS = Path(__file__).resolve().parent.parent / "schemas"
MANIFEST = SCHEMAS / "datasets.json"
MANIFEST_SCHEMA = SCHEMAS / "manifest.schema.json"


def load(name: str) -> Any:
    path = SCHEMAS / name
    assert path.is_file(), f"schemas/{name} is missing"
    return json.loads(path.read_text(encoding="utf-8"))


def local_refs_only(schema: Any, where: str) -> None:
    if isinstance(schema, dict):
        ref = schema.get("$ref")
        assert ref is None or (isinstance(ref, str) and ref.startswith("#")), \
            f"{where}: remote $ref {ref!r}; Homefolder accepts local references only"
        for value in schema.values():
            local_refs_only(value, where)
    elif isinstance(schema, list):
        for value in schema:
            local_refs_only(value, where)


def check_manifest(test: unittest.TestCase, generated: Mapping[str, Any]) -> dict[str, Any]:
    """The committed manifest equals the code's, is well-formed, and its schemas exist and are valid."""
    committed = load(MANIFEST.name)
    test.assertEqual(committed, json.loads(json.dumps(generated)),
                     "schemas/datasets.json differs from the code; regenerate it with `<exporter> datasets --json`")
    meta = load(MANIFEST_SCHEMA.name)
    Draft202012Validator.check_schema(meta)
    errors = sorted(Draft202012Validator(meta).iter_errors(committed), key=lambda e: list(e.path))
    test.assertEqual([], [f"/{'/'.join(map(str, e.path))}: {e.message}" for e in errors])

    referenced = set()
    for entry in committed["datasets"]:
        where = f"datasets.json {entry['id']}"
        test.assertRegex(entry["example_filename"], f"(?:{entry['filename_regex']})", where)
        if entry["direction"] == "output":
            test.assertTrue(entry["example_filename"].startswith(committed["source"] + "."),
                            f"{where}: output file names start with the source")
        test.assertIn(entry["final"], committed["final_values"], where)
        if entry["media_type"] == "application/json":
            test.assertIsNotNone(entry["schema"], f"{where}: JSON content needs a schema")
        if entry["schema"]:
            schema = load(entry["schema"])
            Draft202012Validator.check_schema(schema)
            test.assertEqual(schema.get("$schema"), "https://json-schema.org/draft/2020-12/schema", where)
            test.assertTrue(schema.get("title") and schema.get("description"), f"{where}: title and description")
            local_refs_only(schema, entry["schema"])
            referenced.add(entry["schema"])
    present = {p.name for p in SCHEMAS.glob("*.json")} - {MANIFEST.name, MANIFEST_SCHEMA.name}
    test.assertEqual(set(), present - referenced, "schema files no manifest entry refers to")
    log.debug("manifest: %d entries, %d schemas", len(committed["datasets"]), len(referenced))
    return committed


def check_written(test: unittest.TestCase, files: Mapping[tuple[str, str], bytes], prefix: str = "") -> set[str]:
    """Every (folder, filename) written belongs to exactly one output entry and matches its schema.

    `folder` is relative to the output directory, or to the Homefolder tenant when `prefix` is given.
    Returns the ids of the entries seen, so a test can assert that the run covered what it meant to.
    """
    manifest = load(MANIFEST.name)
    outputs = [e for e in manifest["datasets"] if e["direction"] == "output"]
    validators: dict[str, Draft202012Validator] = {}
    seen: set[str] = set()
    test.assertTrue(files, "the run wrote no files to check")
    for (folder, filename), data in sorted(files.items()):
        if prefix:
            test.assertTrue(folder == prefix or folder.startswith(prefix + "/"), f"{folder} is outside {prefix}")
            relative = folder[len(prefix) + 1:]
        else:
            relative = folder
        matches = [e for e in outputs if e["folder"] == relative and re.fullmatch(e["filename_regex"], filename)]
        test.assertEqual(1, len(matches), f"{folder}/{filename} matches {[e['id'] for e in matches]} in the manifest")
        entry = matches[0]
        seen.add(entry["id"])
        if not entry["schema"]:
            continue
        test.assertEqual(entry["media_type"], "application/json", entry["id"])
        validator = validators.get(entry["schema"])
        if validator is None:
            validator = validators[entry["schema"]] = Draft202012Validator(load(entry["schema"]),
                                                                           format_checker=FormatChecker())
        content = json.loads(data.decode("utf-8"))
        errors = [f"{'/'.join(map(str, e.path)) or '(root)'}: {e.message}" for e in validator.iter_errors(content)]
        test.assertEqual([], errors[:5], f"{folder}/{filename} against schemas/{entry['schema']}")
    log.debug("checked %d files covering %s", len(files), sorted(seen))
    return seen


def local_files(root: Path) -> dict[tuple[str, str], bytes]:
    """(folder, filename) -> bytes for every file under an output directory, skipping dotfiles (state)."""
    found = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and not any(part.startswith(".") for part in path.relative_to(root).parts):
            found[(path.parent.relative_to(root).as_posix(), path.name)] = path.read_bytes()
    return found


ROOT = SCHEMAS.parent
# Headings every README has, in this order (any level; a leading "3. " is ignored). Others may sit between them.
README_SECTIONS = ("Quick start", "Setup", "GitHub Actions", "Output", "Behaviour", "Development", "License")
# Sections every llms.txt has, in this order; a heading may continue ("Invariants and conventions").
LLMS_SECTIONS = ("Code map", "Output schemas", "Invariants", "Developing")


def headings(markdown: str) -> list[str]:
    """Heading texts outside fenced code blocks, without #s or a leading step number."""
    found, fenced = [], False
    for line in markdown.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and re.match(r"#{1,6} ", line):
            found.append(re.sub(r"^#+\s+(\d+\.\s+)?", "", line).strip())
    return found


def assert_in_order(test: unittest.TestCase, found: list[str], wanted: tuple[str, ...], where: str) -> None:
    positions = []
    for name in wanted:
        matches = [i for i, h in enumerate(found) if h == name or h.startswith(name + " ")]
        test.assertTrue(matches, f"{where} needs a '{name}' section; it has {found}")
        positions.append(matches[0])
    test.assertEqual(sorted(positions), positions, f"{where} sections must come in the order {wanted}")


def check_docs(test: unittest.TestCase) -> None:
    """README and llms.txt follow the shared layout and point readers at schemas/."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    llms = (ROOT / "llms.txt").read_text(encoding="utf-8")
    assert_in_order(test, headings(readme), README_SECTIONS, "README.md")
    assert_in_order(test, headings(llms), LLMS_SECTIONS, "llms.txt")
    test.assertIn("actions/workflows/ci.yml/badge.svg", readme, "README.md starts with the CI badge")
    for doc, name in ((readme, "README.md"), (llms, "llms.txt")):
        test.assertIn("schemas/datasets.json", doc, f"{name} links the manifest")
    test.assertIn("](llms.txt)", readme, "README.md links llms.txt")
    manifest = load(MANIFEST.name)
    for entry in manifest["datasets"]:
        if entry["schema"]:
            test.assertIn(f"schemas/{entry['schema']}", llms, f"llms.txt links every schema ({entry['id']})")
    test.assertIn("schemas/manifest.schema.json", llms, "llms.txt links the manifest format")
