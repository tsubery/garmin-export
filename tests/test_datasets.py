import os
import re
import subprocess
import sys
import unittest
from datetime import date
from pathlib import Path

from garmin_export.datasets import DATASETS, date_windows, folders, item_date, split_by_day
from garmin_export.sinks import DEFAULT_HOMEFOLDER_BASE, setup_link

BY_NAME = {ds.name: ds for ds in DATASETS}


class DateWindowsTest(unittest.TestCase):
    def test_windows_cover_range_without_gaps_or_overlap(self):
        windows = list(date_windows(date(2026, 1, 1), date(2026, 3, 1), 28))
        self.assertEqual(windows[0], (date(2026, 1, 1), date(2026, 1, 28)))
        self.assertEqual(windows[1], (date(2026, 1, 29), date(2026, 2, 25)))
        self.assertEqual(windows[-1], (date(2026, 2, 26), date(2026, 3, 1)))

    def test_single_day(self):
        self.assertEqual(list(date_windows(date(2026, 1, 1), date(2026, 1, 1), 31)),
                         [(date(2026, 1, 1), date(2026, 1, 1))])


class ItemDateTest(unittest.TestCase):
    def test_shapes_seen_in_the_spec(self):
        self.assertEqual(item_date({"calendarDate": "2026-05-02"}), date(2026, 5, 2))
        self.assertEqual(item_date({"date": "2026-05-02"}), date(2026, 5, 2))
        # DateWeightDTO: `date` is epoch millis, calendarDate is the string.
        self.assertEqual(item_date({"date": 1777680000000, "calendarDate": "2026-05-02"}), date(2026, 5, 2))
        self.assertEqual(item_date({"calendarDate": {"date": "2026-05-02T00:00:00.0", "localDate": "2026-05-02"}}),
                         date(2026, 5, 2))
        self.assertEqual(item_date({"generic": {"calendarDate": "2026-05-02"}, "cycling": None}), date(2026, 5, 2))
        self.assertIsNone(item_date({"value": 1}))


class SplitByDayTest(unittest.TestCase):
    def test_unwraps_and_drops_days_outside_window(self):
        response = {"data": [{"calendarDate": "2026-05-01"}, {"calendarDate": "2026-05-02"},
                             {"calendarDate": "2026-05-09"}]}
        result = split_by_day(BY_NAME["daily-summaries"], response, date(2026, 5, 1), date(2026, 5, 2))
        self.assertEqual(result, {date(2026, 5, 1): {"calendarDate": "2026-05-01"},
                                  date(2026, 5, 2): {"calendarDate": "2026-05-02"}})

    def test_multi_dataset_always_stores_lists(self):
        response = [{"calendarDate": "2026-05-01", "weight": 1}, {"calendarDate": "2026-05-01", "weight": 2},
                    {"calendarDate": "2026-05-02", "weight": 3}]
        result = split_by_day(BY_NAME["weight"], response, date(2026, 5, 1), date(2026, 5, 2))
        self.assertEqual([i["weight"] for i in result[date(2026, 5, 1)]], [1, 2])
        self.assertEqual([i["weight"] for i in result[date(2026, 5, 2)]], [3])

    def test_unexpected_duplicates_are_kept_not_dropped(self):
        response = [{"calendarDate": "2026-05-01", "v": 1}, {"calendarDate": "2026-05-01", "v": 2}]
        with self.assertLogs("garmin_export.datasets", "WARNING"):
            result = split_by_day(BY_NAME["steps"], response, date(2026, 5, 1), date(2026, 5, 1))
        self.assertEqual(len(result[date(2026, 5, 1)]), 2)


class RequestForTest(unittest.TestCase):
    def test_path_and_query_placeholders(self):
        self.assertEqual(BY_NAME["steps"].request_for(date(2026, 1, 1), date(2026, 1, 28)),
                         ("/usersummary-service/stats/steps/daily/2026-01-01/2026-01-28", {}))
        self.assertEqual(BY_NAME["sleep"].request_for(date(2026, 1, 1), date(2026, 1, 2))[1],
                         {"startDate": "2026-01-01", "endDate": "2026-01-02"})
        self.assertTrue(BY_NAME["heart-rate"].per_day)
        self.assertFalse(BY_NAME["sleep"].per_day)


class ReadmeTest(unittest.TestCase):
    def test_readme_matches_default_homefolder_link_command(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("HOMEFOLDER_")}
        output = subprocess.check_output(
            [sys.executable, "-m", "garmin_export", "homefolder-link"], env=env, text=True
        )
        readme = (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
        links = re.findall(r"\((https://homefolder\.ai/dashboard/permissions/request\?[^)]+)\)", readme)
        self.assertEqual(links, output.splitlines(), "regenerate the README link with garmin-export homefolder-link")
        self.assertEqual(len(links), 1)

    def test_setup_link_in_readme_matches_the_datasets(self):
        readme = (Path(__file__).parent.parent / "README.md").read_text()
        expected = setup_link(DEFAULT_HOMEFOLDER_BASE, "fitness", folders())
        self.assertIn(f"]({expected})", readme,
                      "README setup link is stale; regenerate it with `garmin-export homefolder-link`")


if __name__ == "__main__":
    unittest.main()
