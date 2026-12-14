"""Download progress on stderr: one line per unit of work, one dot per Garmin request.

    14:02:11 steps 2026-11-14 .. 2026-12-11 ● 28 file(s)
    14:02:12 heart-rate 2026-12-10 ●
    14:02:13 activity 2026-12-10 21345678 Morning Run ●●● 3 file(s)

On a terminal the dot of the request in flight blinks and turns solid when the
request ends (x when it failed). Anywhere else (CI logs, pipes) dots are written
only when requests end, with no cursor movement.

Without labels (quiet, the default off a terminal) only the dots are shown,
DOTS_PER_LINE to a line: which days had data, or how many requests a day took,
says something about the person, and CI logs of public repositories are public.

    14:02:11 ●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●●

Log records share the stream. ProgressLogHandler ends the open line before a
record and redraws it afterwards, so the two never end up on the same line.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TextIO

log = logging.getLogger(__name__)

BLINK_SECONDS = 0.5
DOTS_PER_LINE = 60


def _clock() -> str:
    return time.strftime("%H:%M:%S")


class NullProgress:
    """Progress that shows nothing; the default for library use and --no-progress."""

    def begin(self, label: str) -> None: ...
    def request_started(self) -> None: ...
    def request_finished(self, ok: bool) -> None: ...
    def end(self, note: str = "") -> None: ...
    def close(self) -> None: ...

    @contextmanager
    def paused(self) -> Iterator[None]:
        yield


class Progress(NullProgress):
    def __init__(self, stream: TextIO, *, live: bool | None = None, labels: bool = True,
                 blink_seconds: float | None = BLINK_SECONDS, clock: Callable[[], str] = _clock):
        self.stream = stream
        self.labels = labels
        self.live = is_terminal(stream) if live is None else live
        self.clock = clock
        self.lock = threading.RLock()
        self.done, self.failed = ("●", "x") if _can_encode(stream, "●") else ("*", "x")
        self._header: str | None = None
        self._marks: list[str] = []
        self._pending = False
        # Whether the current terminal line holds our output and the cursor is at its end.
        self._line_open = False
        self._dot_visible = False
        self._blink_seconds = blink_seconds
        self._blinker: threading.Thread | None = None
        self._closed = threading.Event()

    def begin(self, label: str) -> None:
        with self.lock:
            assert not self._pending, f"progress line {label!r} began during a request"
            if not self.labels:
                if self._header is None:
                    self._header = f"{self.clock()} "
                    self._marks = []
                    self._draw()
                return
            self._end_line()
            self._header = f"{self.clock()} {label} "
            self._marks = []
            self._draw()

    def request_started(self) -> None:
        with self.lock:
            assert not self._pending, "Garmin requests are made one at a time"
            if self._header is None:
                # Requests outside a labelled unit of work still get a line.
                self.begin("request")
            self._pending = True
            if self.live:
                self._write(self.done)
                self._dot_visible = True
                self._start_blinker()

    def request_finished(self, ok: bool) -> None:
        with self.lock:
            assert self._pending, "request_finished without request_started"
            mark = self.done if ok else self.failed
            self._pending = False
            self._marks.append(mark)
            if self.live and self._line_open:
                self._write("\b" + mark)
            elif not self.live:
                self._write(mark)
            if not self.labels and len(self._marks) >= DOTS_PER_LINE:
                self._end_line()
                self._header = None

    def end(self, note: str = "") -> None:
        with self.lock:
            assert not self._pending, "progress line ended during a request"
            if self._header is None or not self.labels:
                return
            if note:
                self._write((" " if self._marks else "") + note)
            self._end_line()
            self._header = None

    def close(self) -> None:
        self._closed.set()
        with self.lock:
            self._end_line()
            self._header = None

    @contextmanager
    def paused(self) -> Iterator[None]:
        """Moves the open line out of the way of other output on the same stream."""
        with self.lock:
            if not self.labels and self.live and self._pending and self._line_open:
                # The dot in flight moves to the fresh line below.
                self._write("\b \b")
            self._end_line()
            try:
                yield
            finally:
                if not self.labels:
                    # A fresh line: redrawn dots would be counted twice.
                    self._marks = []
                    self._header = None
                    if self._pending:
                        self._header = f"{self.clock()} "
                        self._draw()
                elif self._header is not None:
                    self._draw()

    def blink(self) -> None:
        """Toggles the dot of the request in flight; called by the blinker thread."""
        with self.lock:
            if self.live and self._pending and self._line_open:
                self._dot_visible = not self._dot_visible
                self._write("\b" + (self.done if self._dot_visible else " "))

    def _draw(self) -> None:
        assert self._header is not None
        text = self._header + "".join(self._marks)
        if self._pending and self.live:
            text += self.done
            self._dot_visible = True
        self._write(text)
        self._line_open = True

    def _end_line(self) -> None:
        if self._line_open:
            self._write("\n")
            self._line_open = False

    def _write(self, text: str) -> None:
        self.stream.write(text)
        self.stream.flush()

    def _start_blinker(self) -> None:
        if self._blinker is not None or not self._blink_seconds:
            return

        def run() -> None:
            while not self._closed.wait(self._blink_seconds):
                self.blink()

        self._blinker = threading.Thread(target=run, name="garmin-export-progress", daemon=True)
        self._blinker.start()


class ProgressLogHandler(logging.StreamHandler):
    """A stream handler that writes log records around the progress line."""

    def __init__(self, progress: NullProgress, stream: TextIO):
        super().__init__(stream)
        self.progress = progress

    def emit(self, record: logging.LogRecord) -> None:
        with self.progress.paused():
            super().emit(record)


def is_terminal(stream: TextIO) -> bool:
    try:
        return stream.isatty() and os.environ.get("TERM") != "dumb"
    except (AttributeError, ValueError):
        return False


def _can_encode(stream: TextIO, text: str) -> bool:
    try:
        text.encode(getattr(stream, "encoding", None) or "utf-8")
    except (LookupError, UnicodeEncodeError):
        return False
    return True
