import io
import logging
import unittest

from garmin_export.progress import Progress, ProgressLogHandler


def progress(live: bool) -> tuple[Progress, io.StringIO]:
    stream = io.StringIO()
    return Progress(stream, live=live, blink_seconds=None, clock=lambda: "12:00:00"), stream


def screen(raw: str) -> str:
    """What a terminal shows: each backspace overwrites the character before it."""
    lines, line = [], []
    for ch in raw:
        if ch == "\b":
            line.pop()
        elif ch == "\n":
            lines.append("".join(line))
            line = []
        else:
            line.append(ch)
    return "\n".join(lines + ["".join(line)])


class PlainProgressTest(unittest.TestCase):
    def test_dots_are_written_when_requests_end(self):
        p, out = progress(live=False)
        p.begin("steps 2026-12-01 .. 2026-12-07")
        p.request_started()
        self.assertEqual(out.getvalue(), "12:00:00 steps 2026-12-01 .. 2026-12-07 ")
        p.request_finished(ok=True)
        p.request_started()
        p.request_finished(ok=False)
        p.end("7 file(s)")
        p.begin("profile")
        p.end("no data")
        self.assertEqual(out.getvalue(), "12:00:00 steps 2026-12-01 .. 2026-12-07 ●x 7 file(s)\n"
                                         "12:00:00 profile no data\n")
        self.assertNotIn("\b", out.getvalue())

    def test_requests_without_a_line_get_one(self):
        p, out = progress(live=False)
        p.request_started()
        p.request_finished(ok=True)
        p.close()
        self.assertEqual(out.getvalue(), "12:00:00 request ●\n")


class LiveProgressTest(unittest.TestCase):
    def test_the_dot_in_flight_blinks_and_turns_solid(self):
        p, out = progress(live=True)
        p.begin("heart-rate 2026-12-10")
        p.request_started()
        self.assertEqual(screen(out.getvalue()), "12:00:00 heart-rate 2026-12-10 ●")
        p.blink()
        self.assertEqual(screen(out.getvalue()), "12:00:00 heart-rate 2026-12-10  ")
        p.blink()
        p.blink()
        p.request_finished(ok=True)
        self.assertEqual(screen(out.getvalue()), "12:00:00 heart-rate 2026-12-10 ●")
        p.blink()  # nothing in flight: no change
        p.end("1 file(s)")
        self.assertEqual(screen(out.getvalue()), "12:00:00 heart-rate 2026-12-10 ● 1 file(s)\n")

    def test_failed_requests_show_an_x(self):
        p, out = progress(live=True)
        p.begin("sleep 2026-12-10")
        p.request_started()
        p.request_finished(ok=False)
        p.end("failed")
        self.assertEqual(screen(out.getvalue()), "12:00:00 sleep 2026-12-10 x failed\n")

    def test_log_records_get_their_own_line_and_the_progress_line_is_redrawn(self):
        p, out = progress(live=True)
        logger = logging.getLogger("test_progress")
        logger.propagate = False
        handler = ProgressLogHandler(p, out)
        handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)

        p.begin("activity 2026-12-10 42")
        p.request_started()
        p.request_finished(ok=True)
        p.request_started()
        p.blink()  # dot hidden when the record arrives
        logger.warning("retrying")
        p.request_finished(ok=True)
        p.end("2 file(s)")
        self.assertEqual(screen(out.getvalue()), "12:00:00 activity 2026-12-10 42 ● \n"
                                                 "WARNING retrying\n"
                                                 "12:00:00 activity 2026-12-10 42 ●● 2 file(s)\n")


class InvariantTest(unittest.TestCase):
    def test_requests_are_sequential_and_lines_end_after_them(self):
        p, _ = progress(live=False)
        p.begin("steps")
        p.request_started()
        with self.assertRaises(AssertionError):
            p.request_started()
        with self.assertRaises(AssertionError):
            p.begin("next")
        with self.assertRaises(AssertionError):
            p.end()


if __name__ == "__main__":
    unittest.main()
