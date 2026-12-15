"""What to export: the Garmin endpoints, grouped into per-day datasets.

Each dataset is written as one file per calendar day: `<dataset>/<YYYY-MM-DD>.json`.
Range endpoints are requested in windows no larger than the API allows and
their responses split by each item's date; per-day endpoints (those whose path
or params use `{date}`) are requested once per day and stored as returned.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

log = logging.getLogger(__name__)

RANGE_PARAMS = {"startDate": "{start}", "endDate": "{end}"}


@dataclass(frozen=True)
class Dataset:
    name: str
    path: str
    params: dict[str, str] = field(default_factory=dict)
    # Max days per request, as documented in the API spec. Endpoints with no
    # documented limit use 31.
    window: int = 31
    # Key holding the item list when the response wraps it in an object.
    unwrap: str | None = None
    # Several items per day (e.g. multiple weigh-ins): the day file holds a list.
    multi: bool = False
    description: str = ""

    @property
    def per_day(self) -> bool:
        return "{date}" in self.path or any("{date}" in v for v in self.params.values())

    def request_for(self, start: date, end: date) -> tuple[str, dict[str, str]]:
        assert start <= end, f"{self.name}: {start} after {end}"
        assert not self.per_day or start == end, f"{self.name} is requested one day at a time"
        assert (end - start).days < self.window, f"{self.name}: {start}..{end} exceeds {self.window} days"
        values = {"start": start.isoformat(), "end": end.isoformat(), "date": start.isoformat()}
        return self.path.format(**values), {k: v.format(**values) for k, v in self.params.items()}


DATASETS = [
    Dataset("daily-summaries", "/usersummary-service/v2/dailysummaries", RANGE_PARAMS, window=365,
            unwrap="data", description="Steps, calories, HR, stress, Body Battery, respiration, SpO2 per day"),
    Dataset("steps", "/usersummary-service/stats/steps/daily/{start}/{end}", window=28,
            description="Daily steps, distance, goal"),
    Dataset("stress", "/usersummary-service/stats/stress/daily/{start}/{end}", window=28,
            description="Daily stress values"),
    Dataset("hydration", "/usersummary-service/stats/hydration/daily/{start}/{end}",
            description="Daily hydration intake and goal"),
    Dataset("sleep", "/sleep-service/sleep/dailySleepSummariesByDate", RANGE_PARAMS,
            description="Nightly sleep summary (stages, score, SpO2, respiration)"),
    Dataset("body-battery", "/wellness-service/wellness/bodyBattery/reports/daily", RANGE_PARAMS,
            description="Body Battery charge/drain with intraday values"),
    Dataset("hrv", "/hrv-service/hrv/daily/{start}/{end}", unwrap="hrvSummaries",
            description="Nightly HRV summary and baseline"),
    Dataset("vo2max", "/metrics-service/metrics/maxmet/daily/{start}/{end}",
            description="VO2 Max estimates (generic/cycling/rowing)"),
    Dataset("wellness-activities", "/wellnessactivity-service/activity/summary/range/{start}/{end}",
            multi=True, description="Wellness activities (e.g. breathwork, meditation)"),
    Dataset("weight", "/weight-service/weight/all/{start}/{end}", window=364, multi=True,
            description="All weigh-ins and body composition"),
    Dataset("weight-daily", "/weight-service/weight/range/{start}/{end}", {"includeAll": "true"},
            unwrap="dailyWeightSummaries", description="Per-day weight summary (latest/min/max)"),
    Dataset("heart-rate", "/wellness-service/wellness/dailyHeartRate", {"date": "{date}"},
            description="Intraday heart rate (one request per day)"),
    Dataset("user-summary", "/usersummary-service/usersummary/daily", {"calendarDate": "{date}"},
            description="Daily wellness totals, flat format (one request per day)"),
    Dataset("spo2", "/wellness-service/wellness/daily/spo2acclimation/{date}",
            description="Intraday SpO2 and acclimation (one request per day)"),
    Dataset("hrv-readings", "/hrv-service/hrv/{date}",
            description="Overnight HRV readings (one request per day)"),
    Dataset("sleep-detail", "/sleep-service/sleep/dailySleep", {"date": "{date}"},
            description="Sleep detail for a night (one request per day)"),
    Dataset("nutrition", "/nutrition-service/food/logs/{date}",
            description="Food logs and nutrition goals (one request per day)"),
    Dataset("menstrual-cycle", "/periodichealth-service/menstrualcycle/summary/{date}",
            description="Menstrual cycle summary (one request per day)"),
    Dataset("menstrual-day", "/periodichealth-service/menstrualcycle/dayview/{date}",
            {"includeAnalysis": "true"},
            description="Menstrual cycle day view with logged symptoms (one request per day)"),
]

# Current-state documents, re-fetched each run: (folder, filename stem, path).
# Path placeholders: {today}, {history_start}, {horizon}.
SNAPSHOTS = [
    ("profile", "settings", "/userprofile-service/userprofile/settings"),
    ("profile", "heart-rate-zones", "/biometric-service/heartRateZones/v2"),
    ("profile", "fitness-age", "/fitnessage-service/fitnessage/v2/{today}"),
    ("profile", "activity-types", "/activity-service/activity/activityTypes/simple"),
    # Goals span date intervals rather than days, so one wide query captures them all.
    ("profile", "weight-goals", "/goal-service/goal/user/effective/weightgoal/{history_start}/{horizon}"),
]

ACTIVITY_KINDS = ("activities", "activity-workouts", "activity-files")

# Every file name starts with the source, so exporters for other devices can
# write to the same folders without colliding: garmin.2026-12-10.json.
FILE_PREFIX = "garmin."


def _check_definitions() -> None:
    """Invariants the rest of the code relies on; runs at import, so a bad edit fails every test."""
    names = [ds.name for ds in DATASETS]
    assert len(names) == len(set(names)), "dataset names must be unique"
    assert not set(names) & set(ACTIVITY_KINDS) and "profile" not in names, "folder names must be unique"
    for ds in DATASETS:
        assert ds.path.startswith("/"), ds.name
        # Range maxima from docs/garmin-personal-openapi.json; the largest is 365 (v2 dailysummaries).
        assert 1 <= ds.window <= 365, ds.name
        assert ds.per_day or {"{start}", "{end}"} <= _placeholders(ds), f"{ds.name} needs {{start}} and {{end}}"
    assert FILE_PREFIX.endswith(".") and "/" not in FILE_PREFIX


def _placeholders(ds: Dataset) -> set[str]:
    text = ds.path + "".join(ds.params.values())
    return {p for p in ("{start}", "{end}", "{date}") if p in text}


def folders(selection: set[str] | None = None) -> list[str]:
    """Output folders (under the Homefolder prefix) in export order, optionally only those selected."""
    names = [ds.name for ds in DATASETS] + list(ACTIVITY_KINDS) + ["profile"]
    return [name for name in names if selection is None or name in selection]

EXTRA_SELECTIONS = {
    "activities": "Activity details, one JSON per activity",
    "activity-workouts": "Workouts followed during each activity (only when there are any)",
    "activity-files": "Original activity files (usually .fit), one per activity",
    "profile": "Profile settings, HR zones, fitness age, activity types, weight goals (overwritten each run)",
}


def date_windows(start: date, end: date, days: int) -> Iterator[tuple[date, date]]:
    """Consecutive windows of at most `days` days covering start..end exactly."""
    assert days >= 1, days
    while start <= end:
        window_end = min(start + timedelta(days=days - 1), end)
        yield start, window_end
        start = window_end + timedelta(days=1)


def item_date(item: Any) -> date | None:
    if not isinstance(item, dict):
        return None
    candidates = [item.get("calendarDate"), item.get("date"), item.get("summaryDate")]
    # MaxMetDTO nests a per-sport object that carries the date.
    candidates += [v.get("calendarDate") for v in item.values() if isinstance(v, dict)]
    for value in candidates:
        if isinstance(value, dict):
            value = value.get("localDate") or value.get("date")
        if isinstance(value, str):
            try:
                return date.fromisoformat(value[:10])
            except ValueError:
                continue
    return None


def split_by_day(dataset: Dataset, response: Any, start: date, end: date) -> dict[date, Any]:
    items = response.get(dataset.unwrap) if dataset.unwrap and isinstance(response, dict) else response
    if items is None:
        return {}
    if not isinstance(items, list):
        items = [items]
    grouped: dict[date, list[Any]] = defaultdict(list)
    undated = 0
    for item in items:
        day = item_date(item)
        if day is None:
            undated += 1
        elif start <= day <= end:
            grouped[day].append(item)
    if undated:
        log.warning("%s: skipped %d item(s) without a recognisable date", dataset.name, undated)
    by_day: dict[date, Any] = {}
    crowded = 0
    for day, day_items in grouped.items():
        if dataset.multi or len(day_items) > 1:
            if not dataset.multi:
                crowded += 1
                log.debug("%s %s: %d items for one day", dataset.name, day, len(day_items))
            by_day[day] = day_items
        else:
            by_day[day] = day_items[0]
    if crowded:
        # No days in the warning: CI logs may be public.
        log.warning("%s: %d day(s) with several items; storing them as lists", dataset.name, crowded)
    return by_day


def has_data(value: Any) -> bool:
    return value not in (None, {}, [], "")


_check_definitions()
