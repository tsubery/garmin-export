"""Runs the CLI against one local HTTP server that fakes both Garmin and Homefolder."""

import base64
import gzip
import io
import json
import os
import tempfile
import threading
import time
import unittest
import zipfile
import zoneinfo
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

from garmin_export.cli import main
from garmin_export.datasets import folders

API_KEY = "test-api-key"
HF_TOKEN = "test-hf-token"
FIT_BYTES = b"\x0e\x10fake-fit-data"
ACTIVITY_DAY = "2026-03-02"


def fake_jwt() -> str:
    claims = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + 86400}).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJub25lIn0.{claims}.sig"


def days(start: str, end: str):
    d, last = date.fromisoformat(start), date.fromisoformat(end)
    result = []
    while d <= last:
        result.append(d.isoformat())
        d += timedelta(days=1)
    return result


class FakeServer(BaseHTTPRequestHandler):
    log_message = lambda *a: None  # noqa: E731

    def do_POST(self):
        self.server.requests.append(("POST", self.path))
        if self.path.endswith("/personal-api-key/token") and self.headers["Authorization"] == f"ApiKey {API_KEY}":
            return self.reply(200, fake_jwt().encode(), "text/plain")
        self.reply(401, b"")

    def do_GET(self):
        self.server.requests.append(("GET", self.path))
        if not self.headers.get("Authorization", "").startswith("Bearer eyJ"):
            return self.reply(401, b"")
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        parts = url.path.strip("/").split("/")
        srv = self.server
        if url.path.startswith("/usersummary-service/stats/steps/daily/"):
            start, end = parts[-2:]
            assert len(days(start, end)) <= 28
            return self.json([{"calendarDate": d, "totalSteps": 1000} for d in days(start, end)])
        if url.path == "/usersummary-service/v2/dailysummaries":
            return self.json({"data": [{"calendarDate": d, "includesWellnessData": d >= srv.history_start,
                                        "includesActivityData": False}
                                       for d in days(q["startDate"], q["endDate"])]})
        if url.path.startswith("/weight-service/weight/all/"):
            return self.json([{"date": 0, "calendarDate": parts[-2], "weight": 70000.0},
                              {"date": 0, "calendarDate": parts[-2], "weight": 70100.0}])
        if url.path == "/wellness-service/wellness/dailyHeartRate":
            if q["date"] == srv.missing_hr_day:
                return self.reply(404, b"")
            if q["date"] in srv.broken_hr_days:
                return self.reply(400, b"bad day")
            return self.json({"calendarDate": q["date"], "heartRateValues": [[0, 60]]})
        if url.path == "/usersummary-service/usersummary/daily" and srv.last_sync:
            return self.json({"calendarDate": q["calendarDate"], "lastSyncTimestampGMT": srv.last_sync})
        if url.path.startswith("/periodichealth-service/"):
            return self.reply(403, b"feature not enabled")
        if url.path.startswith("/goal-service/goal/user/effective/weightgoal/"):
            return self.json({"userGoals": [{"goalValue": 70000, "startDate": parts[-2]}], "userGoalRanges": []})
        if url.path == "/activitylist-service/activities/search/activities":
            assert q["excludeChildren"] == "false"
            activity = {"activityId": 42, "activityName": srv.activity_name,
                        "startTimeLocal": f"{ACTIVITY_DAY} 07:00:00"}
            in_range = q.get("startDate", "") <= ACTIVITY_DAY <= q.get("endDate", "9999")
            return self.json([activity] if q["start"] == "0" and in_range else [])
        if url.path == "/activity-service/activity/42":
            return self.json({"activityId": 42, "activityName": srv.activity_name})
        if url.path == "/activity-service/activity/42/workouts":
            return self.json([{"workoutName": "Intervals"}])
        if url.path == "/download-service/files/activity/42":
            if srv.download_broken:
                return self.reply(400, b"not available")
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("../../evil/42_ACTIVITY.FIT", FIT_BYTES)
            return self.reply(200, buf.getvalue(), "application/x-zip-compressed")
        if url.path == "/userprofile-service/userprofile/settings":
            return self.json({"userData": {"measurementSystem": "metric"}})
        self.reply(404, b"")

    def do_PUT(self):
        self.server.requests.append(("PUT", self.path))
        if self.headers["Authorization"] != f"Bearer {HF_TOKEN}":
            return self.reply(401, b"")
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        if any(self.path.endswith("/" + t) or f"/{t}/" in self.path for t in self.server.forbidden_topics):
            return self.reply(403, b'{"type":"about:blank","title":"Forbidden","status":403}')
        if self.path.startswith("/v1/topics/"):
            assert json.loads(body) == {"mode": "records"}
            self.server.topics.add(self.path[len("/v1/topics/"):])
            return self.json({"status": "created"}, 201)
        topic, filename = self.path[len("/v1/documents/"):].rsplit("/", 1)
        if topic not in self.server.topics:
            return self.reply(404, b'{"type":"about:blank","title":"Not Found","status":404}')
        previous = self.server.docs.get((topic, filename))
        final = self.headers.get("Final") == "true"
        if (topic, filename) in self.server.final_docs:
            if previous != body:
                return self.reply(409, b'{"type":"about:blank","title":"Conflict","status":409}')
            status = "unchanged"
        elif previous == body:
            status = "finalized" if final else "unchanged"
        else:
            status = "created" if previous is None else "replaced"
        if final:
            self.server.final_docs.add((topic, filename))
        self.server.docs[(topic, filename)] = body
        self.server.put_statuses.append(status)
        self.json({"status": status}, 201 if status == "created" else 200)

    def json(self, value, status=200):
        self.reply(status, json.dumps(value).encode(), "application/json")

    def reply(self, status, body, content_type="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class CliTestCase(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeServer)
        srv = self.server
        srv.requests, srv.docs, srv.put_statuses = [], {}, []
        # As created by approving the setup link.
        srv.topics = {f"fitness/{folder}" for folder in folders()}
        srv.history_start = "2026-01-15"
        srv.missing_hr_day = ACTIVITY_DAY
        srv.broken_hr_days = set()
        srv.download_broken = False
        srv.activity_name = "Morning Run"
        srv.forbidden_topics = set()
        srv.final_docs = set()
        srv.last_sync = None
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.origin = f"http://127.0.0.1:{srv.server_address[1]}"
        self.out = Path(tempfile.mkdtemp())
        patcher = mock.patch.dict(os.environ, {"GARMIN_PERSONAL_API_KEY": API_KEY, "HOMEFOLDER_TOKEN": HF_TOKEN})
        patcher.start()
        self.addCleanup(patcher.stop)

    def cli(self, today, *args):
        """Runs the CLI as on `today`; its stderr (progress and logs) is kept in self.stderr."""
        with mock.patch("garmin_export.cli.date") as fake_date, \
                mock.patch("sys.stderr", new=io.StringIO()) as stderr:
            fake_date.today.return_value = today
            fake_date.fromisoformat = date.fromisoformat
            try:
                return main([*args, "--garmin-base-url", self.origin])
            finally:
                self.stderr = stderr.getvalue()

    def requested(self, fragment):
        return [p for m, p in self.server.requests if fragment in p]

    def requested_days(self, fragment):
        return sorted(parse_qs(urlparse(p).query)["date"][0] for p in self.requested(fragment))

    def files(self, folder):
        return sorted(p.name for p in (self.out / folder).iterdir())

    def read_json(self, relative):
        return json.loads((self.out / relative).read_text())


class SyncTest(CliTestCase):
    def sync(self, today, *args, datasets="steps,daily-summaries,weight,heart-rate,activities,"
                                          "activity-workouts,activity-files,profile"):
        return self.cli(today, "sync", "--out", str(self.out), "--homefolder-origin", self.origin,
                        "-d", datasets, *args)

    def final(self, folder):
        return sorted(name for topic, name in self.server.final_docs if topic == f"fitness/{folder}")

    SEALING = "steps,user-summary,activities,activity-files,profile"

    def test_seals_days_once_old_and_synced_since(self):
        self.server.last_sync = "2026-03-06T12:00:00.0"
        self.assertEqual(self.sync(date(2026, 3, 10), "--since", "2026-03-01", datasets=self.SEALING), 0)
        old_days = [f"garmin.{d}.json" for d in days("2026-03-01", "2026-03-04")]
        self.assertEqual(self.final("steps"), old_days)
        self.assertEqual(self.final("user-summary"), old_days)
        self.assertEqual(self.final("activities"), [f"garmin.{ACTIVITY_DAY}_42.json"])
        self.assertEqual(self.final("activity-files"), [f"garmin.{ACTIVITY_DAY}_42.fit"])
        self.assertEqual(self.final("profile"), [])

    def test_unsynced_days_stay_provisional(self):
        self.server.last_sync = "2026-02-20T12:00:00.0"
        self.sync(date(2026, 3, 10), "--since", "2026-03-01", datasets=self.SEALING)
        self.assertEqual(self.final("steps"), [])
        self.assertEqual(self.final("activities"), [])
        self.assertEqual(self.final("activity-files"), [f"garmin.{ACTIVITY_DAY}_42.fit"], "originals never change")

    def test_without_user_summary_only_original_files_are_sealed(self):
        self.server.last_sync = "2026-03-06T12:00:00.0"
        self.sync(date(2026, 3, 10), "--since", "2026-03-01", datasets="steps,activities,activity-files")
        self.assertEqual(self.final("steps"), [])
        self.assertEqual(self.final("activity-files"), [f"garmin.{ACTIVITY_DAY}_42.fit"])

    def test_no_seal(self):
        self.server.last_sync = "2026-03-06T12:00:00.0"
        self.sync(date(2026, 3, 10), "--since", "2026-03-01", "--no-seal", datasets=self.SEALING)
        self.assertEqual(self.server.final_docs, set())

    def test_sealing_existing_documents_and_keeping_sealed_ones(self):
        self.sync(date(2026, 3, 10), "--no-seal", datasets="steps,user-summary")
        self.server.last_sync = "2026-03-06T12:00:00.0"
        self.server.docs[("fitness/steps", "garmin.2026-03-05.json")] = b"revised after sealing"
        self.server.final_docs.add(("fitness/steps", "garmin.2026-03-05.json"))
        self.assertEqual(self.sync(date(2026, 3, 10), datasets="steps,user-summary"), 0)
        self.assertIn("garmin.2026-03-04.json", self.final("steps"))
        self.assertIn("finalized", self.server.put_statuses)
        self.assertEqual(self.server.docs[("fitness/steps", "garmin.2026-03-05.json")], b"revised after sealing")
        self.assertRegex(self.stderr, r"Done: .*1 kept-sealed")
        self.assertNotIn("expected one of", self.stderr)

    def test_last_days_to_local_and_homefolder(self):
        self.assertEqual(self.sync(date(2026, 3, 3)), 0)

        self.assertEqual(self.files("steps"), [f"garmin.{d}.json" for d in days("2026-02-25", "2026-03-03")])
        self.assertEqual(len(self.read_json("weight/garmin.2026-02-25.json")), 2)
        self.assertNotIn(f"garmin.{ACTIVITY_DAY}.json", self.files("heart-rate"))
        self.assertEqual(self.read_json(f"activities/garmin.{ACTIVITY_DAY}_42.json")["activityName"], "Morning Run")
        self.assertEqual(self.read_json(f"activity-workouts/garmin.{ACTIVITY_DAY}_42.json"),
                         [{"workoutName": "Intervals"}])
        self.assertEqual((self.out / f"activity-files/garmin.{ACTIVITY_DAY}_42.fit").read_bytes(), FIT_BYTES)
        self.assertFalse((self.out / "evil").exists())
        self.assertEqual(self.read_json("profile/garmin.weight-goals.json")["userGoals"][0]["startDate"], "2000-01-01")
        self.assertEqual([p.name for p in self.out.iterdir() if p.name.startswith(".")], [], "no state kept")

        local = {(f"fitness/{p.parent.name}", p.name): p.read_bytes() for p in self.out.glob("*/*")}
        self.assertEqual(self.server.docs, local)

    def test_reruns_resend_everything_and_destination_dedups(self):
        self.sync(date(2026, 3, 3))
        self.server.requests.clear()
        self.server.put_statuses.clear()
        self.assertEqual(self.sync(date(2026, 3, 3)), 0)
        self.assertEqual(len(self.requested("/download-service/")), 1)
        self.assertEqual(len(self.requested("/v1/documents/fitness/steps/")), 7)
        self.assertEqual(set(self.server.put_statuses), {"unchanged"})

    def test_since_backfills_with_windows_within_api_limits(self):
        self.assertEqual(self.sync(date(2026, 3, 3), "--since", "2026-02-01", datasets="steps"), 0)
        self.assertEqual(len(self.files("steps")), 31)
        self.assertEqual(len(self.requested("/stats/steps/")), 2)

    def test_unsupported_dataset_stops_after_a_few_requests(self):
        code = self.sync(date(2026, 3, 31), "--recent-days", "60", datasets="menstrual-cycle,steps")
        self.assertEqual(code, 1)
        self.assertEqual(len(self.requested("/periodichealth-service/")), 5)
        self.assertEqual(len(self.files("steps")), 60)

    def test_missing_grant_or_topic_points_to_the_setup_link(self):
        self.server.forbidden_topics = {"fitness/steps"}
        with self.assertRaises(SystemExit) as raised:
            self.sync(date(2026, 3, 3), datasets="steps")
        self.assertIn("may not write 'fitness/steps'", str(raised.exception))
        self.assertIn("https://homefolder.ai/dashboard/permissions/request?request=template.", str(raised.exception))

        self.server.topics.discard("fitness/weight")
        with self.assertRaises(SystemExit) as raised:
            self.sync(date(2026, 3, 3), datasets="weight")
        self.assertIn("no topic 'fitness/weight'", str(raised.exception))
        self.assertFalse(self.requested("/v1/topics/"), "the exporter never configures topics")

    def test_setup_link_requests_exact_grants_for_selected_topics(self):
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(main(["homefolder-link", "-x", "menstrual-cycle,menstrual-day",
                                   "--homefolder-prefix", "health"]), 0)
        link = out.getvalue().strip()
        self.assertTrue(link.startswith("https://homefolder.ai/dashboard/permissions/request?request=template."))
        value = link.split("template.", 1)[1]
        self.assertNotIn("=", value)
        request = json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
        topics = [g["topic"] for g in request["grants"]]
        self.assertIn("health/sleep", topics)
        self.assertIn("health/activity-files", topics)
        self.assertNotIn("health/menstrual-cycle", topics)
        self.assertEqual({(g["scope"], tuple(g["operations"])) for g in request["grants"]},
                         {("exact", ("create", "update"))})

    def test_sink_failure_stops_the_run(self):
        (self.out / "daily-summaries").write_text("a file where the folder should be")
        self.assertEqual(self.sync(date(2026, 3, 3), datasets="steps,daily-summaries"), 2)
        self.assertEqual(self.requested("/stats/steps/"), [])

    def test_progress_shows_a_line_per_unit_of_work_and_a_mark_per_request(self):
        self.server.broken_hr_days = {"2026-03-01"}
        self.sync(date(2026, 3, 3), "--recent-days", "3", "-v", datasets="steps,heart-rate,activities")
        lines = [line[9:] for line in self.stderr.splitlines()]
        for expected in ["steps 2026-03-01 .. 2026-03-03 ● 3 file(s)",
                         "heart-rate 2026-03-01 x failed",
                         f"heart-rate {ACTIVITY_DAY} ● no data",
                         "heart-rate 2026-03-03 ● 1 file(s)",
                         "activity search 2026-03-01 .. 2026-03-03 ● 1 found",
                         f"activity {ACTIVITY_DAY} 42 Morning Run ● 1 file(s)"]:
            self.assertIn(expected, lines)
        self.assertRegex(self.stderr, r"(?m)^\d\d:\d\d:\d\d steps ")

    def test_days_activity_ids_and_titles_only_when_verbose(self):
        # stderr is not a terminal here, which makes quiet the default, as in CI.
        self.server.download_broken = True
        self.server.broken_hr_days = {"2026-03-01"}
        for flags, shown in [((), False), (("--no-progress",), False), (("-v",), True),
                             (("-v", "--debug"), True)]:
            self.sync(date(2026, 3, 3), "--recent-days", "3", *flags,
                      datasets="steps,heart-rate,activities,activity-files")
            self.assertEqual("Morning Run" in self.stderr, shown, flags)
            self.assertEqual("/42" in self.stderr or " 42 " in self.stderr, shown, flags)
            self.assertEqual(ACTIVITY_DAY in self.stderr, shown, flags)
            self.assertEqual("2026-03-01:" in self.stderr or "2026-03-01 x" in self.stderr, shown, flags)
            self.assertIn("activity-files: HTTP 400" if not shown else f"activity-files {ACTIVITY_DAY}",
                          self.stderr)
        self.sync(date(2026, 3, 3), "--recent-days", "3", datasets="steps,heart-rate")
        self.assertRegex(self.stderr, r"(?m)^\d\d:\d\d:\d\d [●x]+$")
        self.assertIn("WARNING heart-rate: HTTP 400", self.stderr)

    def test_verbose_by_default_on_a_terminal_unless_quiet(self):
        for flags, shown in [((), True), (("-q",), False)]:
            with mock.patch("garmin_export.cli.is_terminal", return_value=True):
                self.sync(date(2026, 3, 3), "--recent-days", "3", *flags, datasets="activities")
            self.assertEqual(f"activity {ACTIVITY_DAY} 42 Morning Run" in self.stderr, shown, flags)

    def test_no_progress_and_debug_log_file(self):
        log_file = self.out / "debug.log"
        self.sync(date(2026, 3, 3), "--recent-days", "1", "--no-progress", "--log-file", str(log_file),
                  datasets="steps")
        self.assertNotIn("●", self.stderr)
        self.assertNotIn("DEBUG", self.stderr)
        log = log_file.read_text()
        self.assertRegex(log, r"DEBUG garmin_export.http: GET http://127.0.0.1:\d+/usersummary-service/stats/steps/"
                              r"daily/2026-03-03/2026-03-03 -> 200, \d+ B, [\d.]+s")
        self.assertIn("PUT", log)
        for secret in (API_KEY, HF_TOKEN, "eyJ"):
            self.assertNotIn(secret, log)

    def test_warns_when_tz_is_not_an_iana_name(self):
        if not zoneinfo.available_timezones():
            self.skipTest("no timezone database")
        for tz, warned in [("America/Chicago", False), ("CST", True)]:
            with mock.patch.dict(os.environ, {"TZ": tz}):
                self.sync(date(2026, 3, 3), "--recent-days", "1", datasets="steps")
            self.assertEqual("not an IANA time zone name" in self.stderr, warned, tz)

    def test_everything_by_default(self):
        code = self.cli(date(2026, 3, 2), "sync", "--out", str(self.out), "--recent-days", "2")
        self.assertEqual(code, 1)  # only the menstrual endpoints fail on this fake
        for fragment in ("/usersummary-service/usersummary/daily", "/weight-service/weight/range/",
                         "/nutrition-service/", "/hrv-service/hrv/2026-03-01", "/activity/42/workouts"):
            self.assertTrue(self.requested(fragment), fragment)


class ArchiveTest(CliTestCase):
    def archive(self, today, *args, datasets="steps,daily-summaries,heart-rate,activities,activity-files"):
        return self.cli(today, "archive", str(self.out), "-d", datasets, *args)

    def manifest(self):
        return self.read_json(".garmin-export.json")

    def test_discovers_history_and_exports_all_of_it(self):
        self.assertEqual(self.archive(date(2026, 3, 20)), 0)
        self.assertEqual(self.manifest()["history_start"], "2026-01-15")
        self.assertEqual(self.files("steps")[0], "garmin.2026-01-15.json")
        self.assertEqual(self.files("steps")[-1], "garmin.2026-03-20.json")
        # Covered only up to the recent window.
        self.assertEqual(self.manifest()["covered"]["steps"], [["2026-01-15", "2026-03-13"]])
        self.assertEqual((self.out / f"activity-files/garmin.{ACTIVITY_DAY}_42.fit").read_bytes(), FIT_BYTES)

    def test_later_runs_use_the_archive_as_cache(self):
        self.archive(date(2026, 3, 20))
        self.server.requests.clear()

        self.assertEqual(self.archive(date(2026, 3, 21)), 0)
        self.assertEqual(self.requested("sortOrder=asc"), [], "history start is remembered")
        self.assertEqual(self.requested_days("dailyHeartRate"), days("2026-03-14", "2026-03-21"))
        self.assertEqual([p.split("/")[-2] for p in self.requested("/stats/steps/")], ["2026-03-14"])

    def test_recent_activity_details_are_refreshed_but_files_reused(self):
        self.archive(date(2026, 3, 3))
        self.server.requests.clear()
        self.server.activity_name = "Renamed"
        self.assertEqual(self.archive(date(2026, 3, 4)), 0)
        self.assertEqual(self.read_json(f"activities/garmin.{ACTIVITY_DAY}_42.json")["activityName"], "Renamed")
        self.assertEqual(self.requested("/download-service/"), [])

    def test_settled_activities_are_not_refetched(self):
        self.archive(date(2026, 3, 20))
        self.server.requests.clear()
        self.assertEqual(self.archive(date(2026, 4, 20)), 0)
        self.assertEqual(self.requested("/activity-service/activity/42"), [])

    def test_failed_day_is_left_uncovered_and_retried(self):
        self.server.broken_hr_days = {"2026-02-10"}
        self.assertEqual(self.archive(date(2026, 3, 20), datasets="heart-rate"), 1)
        self.assertEqual(self.manifest()["covered"]["heart-rate"],
                         [["2026-01-15", "2026-02-09"], ["2026-02-11", "2026-03-13"]])

        self.server.broken_hr_days = set()
        self.server.requests.clear()
        self.assertEqual(self.archive(date(2026, 3, 20), datasets="heart-rate"), 0)
        self.assertEqual(self.requested_days("dailyHeartRate")[0], "2026-02-10")
        self.assertTrue((self.out / "heart-rate/garmin.2026-02-10.json").exists())

    def test_unsupported_dataset_stays_uncovered(self):
        self.assertEqual(self.archive(date(2026, 3, 20), datasets="menstrual-cycle,steps"), 1)
        self.assertEqual(len(self.requested("/periodichealth-service/")), 5)
        self.assertNotIn("menstrual-cycle", self.manifest()["covered"])
        self.assertIn("steps", self.manifest()["covered"])

    def test_earlier_since_fetches_only_the_gap(self):
        self.archive(date(2026, 3, 20), datasets="heart-rate")
        self.server.requests.clear()
        self.archive(date(2026, 3, 20), "--since", "2026-01-10", datasets="heart-rate")
        self.assertEqual(self.requested_days("dailyHeartRate"),
                         days("2026-01-10", "2026-01-14") + days("2026-03-14", "2026-03-20"))


if __name__ == "__main__":
    unittest.main()
