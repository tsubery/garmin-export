"""Fetches from Garmin and writes every file to all sinks.

Without an Archive (sync mode) the requested range is fetched in full on every
run and nothing is remembered. With one (archive mode) only days the archive
doesn't cover yet are fetched, and finished days are recorded as covered.

Best effort: a failed request costs only what it covers and is retried on the
next run. MAX_CONSECUTIVE_FAILURES in a row end the dataset for this run, so an
endpoint the account doesn't support costs a few requests, not one per day of
history. Sink (destination) failures abort the run: continuing would lose data
silently, and so do failed assertions: those are bugs, not bad days.

Progress: each unit of work (a dataset window, an activity, the profile) is one
progress line, and GarminClient adds a dot per request to it.
"""

from __future__ import annotations

import io
import json
import logging
import re
import time
import zipfile
from collections import Counter
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from datetime import time as clock
from pathlib import Path
from typing import Any, Protocol

from .archive import Archive
from .datasets import (
    ACTIVITY_KINDS,
    DATASETS,
    FILE_PREFIX,
    SNAPSHOTS,
    Dataset,
    date_windows,
    folders,
    has_data,
    item_date,
    split_by_day,
)
from .garmin import GarminClient
from .http import HttpError
from .progress import NullProgress, Progress

log = logging.getLogger(__name__)

ACTIVITY_SEARCH = "/activitylist-service/activities/search/activities"
DAILY_SUMMARIES = "/usersummary-service/v2/dailysummaries"
ACTIVITY_PAGE_SIZE = 50
ACTIVITY_SEARCH_WINDOW_DAYS = 365
MAX_CONSECUTIVE_FAILURES = 5
HISTORY_FLOOR = date(2000, 1, 1)
# Daily-summary probing stops after this many empty years in a row.
EMPTY_YEARS_TO_STOP = 2


class SinkError(Exception):
    pass


class DatasetError(Exception):
    pass


class Sink(Protocol):
    def put(self, folder: str, filename: str, data: bytes, content_type: str, final: bool = False) -> str: ...


class Exporter:
    def __init__(self, client: GarminClient, sinks: list[Sink], *, today: date, archive: Archive | None = None,
                 progress: NullProgress | None = None, verbose: bool = False, seal_after_days: int | None = None):
        assert sinks, "at least one sink"
        self.client = client
        self.sinks = sinks
        self.today = today
        self.archive = archive
        self.progress = progress or NullProgress()
        # Activity ids and titles are personal (an id opens the activity if it is public), and
        # CI logs of public repositories are public, so they are shown only when asked for.
        self.verbose = verbose
        # Sealed (final) files can't be replaced at destinations that support it. A day is sealed
        # once it is seal_after_days old and the device has synced since it ended, so partial
        # data from a watch that hasn't synced yet stays replaceable. None turns sealing off.
        assert seal_after_days is None or seal_after_days >= 1, seal_after_days
        self.seal_after_days = seal_after_days
        # Latest device sync seen in user-summary responses, in UTC.
        self.last_sync: datetime | None = None
        # Write statuses summed over sinks ("created", "replaced", "unchanged", ...).
        self.counts: Counter[str] = Counter()
        # Files exported, each counted once however many sinks received it.
        self.files_written = 0
        self.request_failures = 0
        # Visible progress lines already say what each dataset fetched and wrote; quiet output says neither.
        summarize = verbose and not isinstance(self.progress, Progress)
        self._summary_level = logging.INFO if summarize else logging.DEBUG

    def run(self, selection: set[str], start: date, end: date) -> list[str]:
        """Exports the selection for start..end; returns the names of jobs that didn't complete."""
        assert start <= end, f"start {start} is after end {end}"
        assert selection <= set(folders()), f"unknown selection: {sorted(selection - set(folders()))}"
        failures = []
        jobs: list[tuple[str, Dataset | None]] = [(ds.name, ds) for ds in DATASETS if ds.name in selection]
        activity_kinds = [kind for kind in ACTIVITY_KINDS if kind in selection]
        if activity_kinds:
            jobs.append(("activities", None))
        if "profile" in selection:
            jobs.append(("profile", None))
        # Its responses say when the device last synced, which sealing the other datasets needs.
        jobs.sort(key=lambda job: job[0] != "user-summary")
        for name, dataset in jobs:
            started = time.monotonic()
            try:
                if name == "profile":
                    self.export_snapshots()
                elif dataset is None:
                    self.export_activities(start, end, activity_kinds)
                else:
                    self.export_dataset(dataset, start, end)
            except (SinkError, AssertionError):
                raise
            except Exception as e:
                log.error("%s: %s", name, self._describe(e))
                log.debug("%s failed", name, exc_info=True)
                failures.append(name)
            finally:
                self.progress.end("failed")
            log.debug("%s took %.1fs", name, time.monotonic() - started)
        return failures

    def discover_history_start(self) -> date:
        """Earliest day with data: the first activity, or the first day whose
        daily summary has wellness or activity data, probing back year by year."""
        earliest = self.today
        self.progress.begin("history start search")
        first = self.client.get_json(ACTIVITY_SEARCH, {"start": 0, "limit": 1, "sortOrder": "asc",
                                                       "excludeChildren": "false"})
        if first:
            earliest = min(earliest, date.fromisoformat(str(first[0]["startTimeLocal"])[:10]))

        year_end, empty_years = self.today, 0
        while year_end >= HISTORY_FLOOR and empty_years < EMPTY_YEARS_TO_STOP:
            year_start = max(year_end - timedelta(days=364), HISTORY_FLOOR)
            response = self.client.get_json(DAILY_SUMMARIES, {"startDate": year_start.isoformat(),
                                                              "endDate": year_end.isoformat()})
            days = [item_date(item) for item in (response or {}).get("data", []) if _summary_has_data(item)]
            days = [d for d in days if d]
            if days:
                earliest = min(earliest, min(days))
                empty_years = 0
            else:
                empty_years += 1
            year_end = year_start - timedelta(days=1)
        self.progress.end(f"starts {earliest}")
        return earliest

    def _ranges(self, name: str, start: date, end: date) -> list[tuple[date, date]]:
        if self.archive:
            return self.archive.gaps(name, start, end)
        return [(start, end)] if start <= end else []

    def export_dataset(self, ds: Dataset, start: date, end: date) -> None:
        ranges = self._ranges(ds.name, start, end)
        if not ranges:
            log.log(self._summary_level, "%s: up to date", ds.name)
            return
        log.log(self._summary_level, "%s: %s", ds.name, ", ".join(_format_range(s, e) for s, e in ranges))
        written = failed = consecutive = 0
        for range_start, range_end in ranges:
            for window_start, window_end in date_windows(range_start, range_end, 1 if ds.per_day else ds.window):
                self.progress.begin(f"{ds.name} {_format_range(window_start, window_end)}")
                try:
                    n = self._export_window(ds, window_start, window_end)
                except (SinkError, AssertionError):
                    raise
                except Exception as e:
                    self.progress.end("failed")
                    self._request_failed(ds.name, _format_range(window_start, window_end), e)
                    failed += 1
                    consecutive += 1
                    if consecutive >= MAX_CONSECUTIVE_FAILURES:
                        raise DatasetError(f"stopped after {consecutive} failures in a row") from None
                    continue
                self.progress.end(_files(n))
                written += n
                consecutive = 0
                if self.archive:
                    self.archive.mark(ds.name, window_start, window_end)
        log.log(self._summary_level, "%s: %d day file(s)", ds.name, written)
        if failed:
            raise DatasetError(f"{failed} request(s) failed")

    def _export_window(self, ds: Dataset, start: date, end: date) -> int:
        path, params = ds.request_for(start, end)
        response = self.client.get_json(path, params)
        if ds.per_day:
            by_day = {start: response} if has_data(response) else {}
        else:
            by_day = split_by_day(ds, response, start, end)
        assert all(start <= day <= end for day in by_day), f"{ds.name}: day outside {start}..{end}"
        if ds.name == "user-summary":
            for value in by_day.values():
                self._note_sync(value)
        for day, value in sorted(by_day.items()):
            self.write_json(ds.name, f"{day.isoformat()}.json", value, final=self.sealed(day))
        return len(by_day)

    def _note_sync(self, summary: Any) -> None:
        synced = _parse_utc(summary.get("lastSyncTimestampGMT") if isinstance(summary, dict) else None)
        if synced and (self.last_sync is None or synced > self.last_sync):
            self.last_sync = synced
            log.debug("last device sync %s", synced.isoformat())

    def sealed(self, day: date | None) -> bool:
        """Whether files for this day are final: old enough, and synced after the day ended."""
        if self.seal_after_days is None or day is None or self.last_sync is None:
            return False
        if day > self.today - timedelta(days=self.seal_after_days):
            return False
        # The day ends at local midnight; TZ decides what local is, as it does for "today".
        day_end = datetime.combine(day + timedelta(days=1), clock()).astimezone(timezone.utc)
        return self.last_sync > day_end

    def export_activities(self, start: date, end: date, kinds: list[str]) -> None:
        ranges = self._ranges("activities", start, end)
        if not ranges:
            log.log(self._summary_level, "activities: up to date")
            return
        log.log(self._summary_level, "activities: %s", ", ".join(_format_range(s, e) for s, e in ranges))
        found = failed = consecutive = 0
        for range_start, range_end in ranges:
            for window_start, window_end in date_windows(range_start, range_end, ACTIVITY_SEARCH_WINDOW_DAYS):
                window_ok = True
                label = f"activity search {_format_range(window_start, window_end)}"
                self.progress.begin(label)
                summaries = list(self._search_activities(window_start, window_end))
                self.progress.end(f"{len(summaries)} found")
                for summary in summaries:
                    found += 1
                    activity_id = summary["activityId"]
                    day = _parse_day(summary.get("startTimeLocal"))
                    stem = f"{day or 'undated'}_{activity_id}"
                    todo = [kind for kind in kinds if not self._cached(kind, stem, day)]
                    if not todo:
                        log.debug("activity %s: cached", stem)
                        continue
                    label = f"{day or 'undated'}"
                    if self.verbose:
                        label = f"{label} {activity_id} {str(summary.get('activityName') or '')[:40]}".rstrip()
                    self.progress.begin(f"activity {label}")
                    before = self.files_written
                    for kind in todo:
                        try:
                            self._export_activity_part(kind, activity_id, stem, summary, day)
                        except (SinkError, AssertionError):
                            raise
                        except Exception as e:
                            self._request_failed(kind, label, e)
                            window_ok = False
                            failed += 1
                            consecutive += 1
                            if consecutive >= MAX_CONSECUTIVE_FAILURES:
                                raise DatasetError(f"stopped after {consecutive} failures in a row") from None
                            continue
                        consecutive = 0
                    self.progress.end(_files(self.files_written - before))
                if window_ok and self.archive:
                    self.archive.mark("activities", window_start, window_end)
        log.log(self._summary_level, "activities: %d found", found)
        if failed:
            raise DatasetError(f"{failed} request(s) failed")

    def _cached(self, kind: str, stem: str, day: date | None) -> bool:
        if not self.archive or not self.archive.has_activity(kind, FILE_PREFIX + stem):
            return False
        # Details and workouts get edited after the fact (names, notes); original files don't.
        return kind == "activity-files" or day is None or self.archive.is_settled(day)

    def _search_activities(self, start: date, end: date) -> Iterator[dict]:
        seen: set[int] = set()
        offset = 0
        while True:
            page = self.client.get_json(ACTIVITY_SEARCH, {
                "startDate": start.isoformat(), "endDate": end.isoformat(),
                "start": offset, "limit": ACTIVITY_PAGE_SIZE,
                # Include the legs of multisport activities, which are activities of their own.
                "excludeChildren": "false",
            }) or []
            for summary in page:
                if summary["activityId"] not in seen:
                    seen.add(summary["activityId"])
                    yield summary
            if len(page) < ACTIVITY_PAGE_SIZE:
                return
            offset += ACTIVITY_PAGE_SIZE

    def _export_activity_part(self, kind: str, activity_id: int, stem: str, summary: dict,
                              day: date | None) -> None:
        if kind == "activities":
            detail = self.client.get_json(f"/activity-service/activity/{activity_id}")
            self.write_json(kind, f"{stem}.json", detail if has_data(detail) else summary, final=self.sealed(day))
        elif kind == "activity-workouts":
            workouts = self.client.get_json(f"/activity-service/activity/{activity_id}/workouts")
            if has_data(workouts):
                self.write_json(kind, f"{stem}.json", workouts, final=self.sealed(day))
        else:
            self.write_activity_files(activity_id, stem)

    def write_activity_files(self, activity_id: int, stem: str) -> None:
        content = self.client.get_bytes(f"/download-service/files/activity/{activity_id}")
        # The original upload never changes, so it is final from the start.
        final = self.seal_after_days is not None
        try:
            archive = zipfile.ZipFile(io.BytesIO(content))
        except zipfile.BadZipFile:
            self.write("activity-files", f"{stem}.bin", content, "application/octet-stream", final=final)
            return
        with archive:
            members = [m for m in archive.infolist() if not m.is_dir()]
            for index, member in enumerate(members):
                # Member names come from the archive; only the extension is kept.
                extension = re.sub(r"[^a-z0-9]", "", Path(member.filename).suffix.lower()) or "bin"
                suffix = f"_{index + 1}" if len(members) > 1 else ""
                self.write("activity-files", f"{stem}{suffix}.{extension}",
                           archive.read(member), "application/octet-stream", final=final)

    def export_snapshots(self) -> None:
        values = {
            "today": self.today.isoformat(),
            "history_start": HISTORY_FLOOR.isoformat(),
            "horizon": (self.today + timedelta(days=366)).isoformat(),
        }
        failed = []
        self.progress.begin("profile")
        before = self.files_written
        for folder, stem, path in SNAPSHOTS:
            try:
                value = self.client.get_json(path.format(**values))
            except AssertionError:
                raise
            except Exception as e:
                self._request_failed(folder, stem, e)
                failed.append(stem)
                continue
            if has_data(value):
                self.write_json(folder, f"{stem}.json", value)
        self.progress.end(_files(self.files_written - before))
        if failed:
            raise DatasetError(f"failed: {', '.join(failed)}")

    def _request_failed(self, name: str, what: str, error: Exception) -> None:
        self.request_failures += 1
        if self.verbose:
            log.warning("%s %s: %s", name, what, error)
        else:
            log.warning("%s: %s", name, self._describe(error))
        # HTTP errors explain themselves; anything else (a KeyError, bad JSON) is worth its traceback.
        log.debug("%s %s failed", name, what, exc_info=error)

    def _describe(self, error: Exception) -> str:
        if self.verbose or isinstance(error, DatasetError):
            return str(error)
        # A day, a URL (with an activity id) or a message quoting data could say which days have data.
        return f"HTTP {error.status}" if isinstance(error, HttpError) else type(error).__name__

    def write_json(self, folder: str, filename: str, value: Any, final: bool = False) -> None:
        data = (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode()
        self.write(folder, filename, data, "application/json", final=final)

    def write(self, folder: str, filename: str, data: bytes, content_type: str, final: bool = False) -> None:
        assert folder in folders(), f"unknown folder {folder!r}"
        assert filename and "/" not in filename and not filename.startswith("."), f"bad filename {filename!r}"
        assert isinstance(data, bytes), type(data)
        filename = FILE_PREFIX + filename
        self.files_written += 1
        for sink in self.sinks:
            try:
                status = sink.put(folder, filename, data, content_type, final=final)
            except Exception as e:
                raise SinkError(f"{sink}: {folder}/{filename}: {e}") from e
            self.counts[status] += 1
            log.debug("%s %s/%s: %s", sink, folder, filename, status)


def _summary_has_data(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    flags = [item[key] for key in ("includesWellnessData", "includesActivityData") if key in item]
    return any(flags) if flags else True


def _parse_utc(value: Any) -> datetime | None:
    """A GMT timestamp as Garmin writes it ("2026-12-13T14:05:33.0"), or epoch milliseconds."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value / 1000, timezone.utc)
    try:
        # Seconds precision: Python 3.10 rejects fractions that aren't 3 or 6 digits.
        return datetime.fromisoformat(str(value)[:19]).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _parse_day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _files(n: int) -> str:
    return f"{n} file(s)" if n else "no data"


def _format_range(start: date, end: date) -> str:
    return str(start) if start == end else f"{start} .. {end}"
