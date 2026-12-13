"""A local archive directory that doubles as the cache for later runs.

`.garmin-export.json` in the archive records, per dataset, the date ranges
already fetched. Only days older than the recent window are recorded, because
Garmin keeps revising recent days (late syncs, sleep and HRV finalised later).
Days without data have no file, which is why coverage is recorded rather than
inferred from the files present. Activities are cached by their files.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import date, timedelta
from pathlib import Path

log = logging.getLogger(__name__)

MANIFEST = ".garmin-export.json"
ONE_DAY = timedelta(days=1)

Interval = tuple[date, date]


class Archive:
    def __init__(self, root: Path, *, today: date, recent_days: int):
        self.root = root
        # Days after this are in the recent window: always re-fetched, never recorded.
        self.settled_until = today - timedelta(days=recent_days)
        self._path = root / MANIFEST
        self._data: dict = {"version": 1, "covered": {}}
        if self._path.is_file():
            self._data = json.loads(self._path.read_text())
            if self._data.get("version") != 1:
                raise SystemExit(f"{self._path} has version {self._data.get('version')!r}; "
                                 f"this garmin-export understands version 1")
        self._covered: dict[str, list[Interval]] = {
            name: [(date.fromisoformat(s), date.fromisoformat(e)) for s, e in intervals]
            for name, intervals in self._data.get("covered", {}).items()
        }

    @property
    def history_start(self) -> date | None:
        value = self._data.get("history_start")
        return date.fromisoformat(value) if value else None

    @history_start.setter
    def history_start(self, value: date) -> None:
        self._data["history_start"] = value.isoformat()
        self._save()

    def gaps(self, name: str, start: date, end: date) -> list[Interval]:
        return uncovered(self._covered.get(name, []), start, end)

    def mark(self, name: str, start: date, end: date) -> None:
        """Records start..end as fetched, except the part inside the recent window."""
        assert start <= end, f"{name}: {start} after {end}"
        end = min(end, self.settled_until)
        if start > end:
            log.debug("%s %s..: recent, not recorded", name, start)
            return
        self._covered[name] = merge(self._covered.get(name, []) + [(start, end)])
        log.debug("%s: covered %s", name, self._covered[name])
        self._save()

    def is_settled(self, day: date) -> bool:
        return day <= self.settled_until

    def has_activity(self, kind: str, stem: str) -> bool:
        folder = self.root / kind
        if not folder.is_dir():
            return False
        # Multi-file activities are saved as <stem>_<n>.<ext>; ids contain no underscore.
        return any(folder.glob(f"{stem}.*")) or any(folder.glob(f"{stem}_*.*"))

    def _save(self) -> None:
        self._data["covered"] = {
            name: [[s.isoformat(), e.isoformat()] for s, e in intervals]
            for name, intervals in sorted(self._covered.items())
        }
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=f"{MANIFEST}.")
        with os.fdopen(fd, "w") as f:
            json.dump(self._data, f, indent=1)
        os.replace(tmp, self._path)


def merge(intervals: list[Interval]) -> list[Interval]:
    result: list[Interval] = []
    for start, end in sorted(intervals):
        if result and start <= result[-1][1] + ONE_DAY:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        else:
            result.append((start, end))
    assert all(s <= e for s, e in result), result
    assert all(a[1] + ONE_DAY < b[0] for a, b in zip(result, result[1:], strict=False)), "merged intervals are disjoint"
    return result


def uncovered(covered: list[Interval], start: date, end: date) -> list[Interval]:
    result: list[Interval] = []
    cursor = start
    for covered_start, covered_end in covered:
        if covered_end < cursor:
            continue
        if covered_start > end:
            break
        if covered_start > cursor:
            result.append((cursor, covered_start - ONE_DAY))
        cursor = max(cursor, covered_end + ONE_DAY)
    if cursor <= end:
        result.append((cursor, end))
    return result
