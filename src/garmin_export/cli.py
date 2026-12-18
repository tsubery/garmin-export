"""garmin-export: export your Garmin Connect data to plain files.

  archive DIR      full history into a local directory, which is the cache for later runs
  sync             stateless: the last N days to Homefolder and/or a directory, every run
  homefolder-link  the link that creates the Homefolder folders and token sync needs
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
import zoneinfo
from datetime import date, timedelta
from pathlib import Path

from . import __version__
from .archive import Archive
from .datasets import DATASETS, EXTRA_SELECTIONS, folders
from .exporter import Exporter, SinkError
from .garmin import DEFAULT_BASE_URL, GarminClient
from .manifest import manifest
from .progress import NullProgress, Progress, ProgressLogHandler, is_terminal
from .sinks import DEFAULT_HOMEFOLDER_BASE, HomefolderSink, LocalSink, setup_link

log = logging.getLogger("garmin_export")

GARMIN_KEY_FILE = Path("~/.config/garmin/connect-personal-api-key")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    progress = configure_output(args)
    try:
        return run(args, progress)
    finally:
        progress.close()


def configure_output(args: argparse.Namespace) -> NullProgress:
    """Progress lines and log records on stderr, plus an optional debug log file.

    Only the garmin_export logger is configured, and its handlers are replaced
    on every call, so calling main() repeatedly (as the tests do) doesn't stack them.
    """
    exporting = args.command in ("archive", "sync")
    if getattr(args, "verbose", None) is None:
        args.verbose = is_terminal(sys.stderr)
    progress = NullProgress()
    if exporting and not args.no_progress:
        progress = Progress(sys.stderr, labels=args.verbose)
    console = ProgressLogHandler(progress, sys.stderr)
    console.setLevel(logging.DEBUG if getattr(args, "debug", False) else logging.INFO)
    console.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
    handlers: list[logging.Handler] = [console]
    log_file = getattr(args, "log_file", None)
    if log_file:
        file = logging.FileHandler(log_file.expanduser(), encoding="utf-8")
        file.setLevel(logging.DEBUG)
        file.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        handlers.append(file)
    root = logging.getLogger("garmin_export")
    for handler in root.handlers[:]:
        root.removeHandler(handler)
        handler.close()
    for handler in handlers:
        root.addHandler(handler)
    root.setLevel(min(h.level for h in handlers))
    root.propagate = False
    if exporting:
        log.debug("garmin-export %s on Python %s, args %s", __version__, sys.version.split()[0],
                  {k: v for k, v in vars(args).items() if "token" not in k and "key" not in k})
    return progress


def run(args: argparse.Namespace, progress: NullProgress) -> int:
    if args.command == "datasets":
        print_datasets(as_json=args.json)
        return 0

    selection = resolve_selection(args.datasets) - resolve_selection(args.exclude)
    if not selection:
        raise SystemExit("No datasets selected.")
    if args.command == "homefolder-link":
        print(homefolder_setup_link(args, selection))
        return 0
    check_timezone()
    today = date.today()
    log.debug("Today is %s (TZ=%s, %s)", today, os.environ.get("TZ", "unset"), "/".join(time.tzname))
    client = GarminClient(read_api_key(args), base_url=args.garmin_base_url, progress=progress)

    if args.command == "archive":
        archive = Archive(args.dir.expanduser(), today=today, recent_days=args.recent_days)
        sinks = [LocalSink(archive.root)]
        exporter = Exporter(client, sinks, today=today, archive=archive, progress=progress,
                            verbose=args.verbose)
        start = args.since or archive.history_start
        if start is None:
            log.info("Looking for the start of your Garmin history (once; pass --since to skip)")
            try:
                start = exporter.discover_history_start()
            except Exception as e:
                log.error("Could not find where your history starts (%s); pass --since YYYY-MM-DD", e)
                return 1
            archive.history_start = start
            log.info("History starts %s", start)
        end = today
    else:
        sinks = build_sync_sinks(args, selection)
        seal_after_days = None if args.no_seal else args.seal_after_days
        exporter = Exporter(client, sinks, today=today, progress=progress, verbose=args.verbose,
                            seal_after_days=seal_after_days)
        end = args.until or today
        start = args.since or end - timedelta(days=args.recent_days - 1)
        if start > end:
            raise SystemExit("--since is after --until")

    if args.verbose:
        log.info("Exporting %s .. %s to %s", start, end, ", ".join(map(str, sinks)))
    else:
        log.info("Exporting %s .. %s", start, end)
    log.debug("Selection: %s", ", ".join(sorted(selection)))
    try:
        failures = exporter.run(selection, start, end)
    except SinkError as e:
        log.error("Stopped: could not write %s", e)
        return 2
    statuses = ", ".join(f"{n} {status}" for status, n in sorted(exporter.counts.items()))
    summary = f"{exporter.files_written} file(s) ({statuses})" if statuses else "nothing written"
    if exporter.request_failures:
        summary += f"; {exporter.request_failures} failed request(s), see warnings above"
    log.info("Done: %s", summary)
    if failures:
        log.error("Incomplete: %s (the next run retries)", ", ".join(failures))
        return 1
    return 0


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    selecting = argparse.ArgumentParser(add_help=False)
    sel = selecting.add_argument_group("what to export")
    sel.add_argument("-d", "--datasets", default="all",
                     help="comma-separated names to export (default: all); see the datasets command")
    sel.add_argument("-x", "--exclude", default="",
                     help="comma-separated names to skip, e.g. menstrual-cycle,menstrual-day")

    homefolder = argparse.ArgumentParser(add_help=False)
    hf = homefolder.add_argument_group("homefolder")
    hf.add_argument("--homefolder-prefix", default=os.environ.get("HOMEFOLDER_PREFIX", "fitness"),
                    help="parent folder, vendor-neutral so another device's exporter can share it "
                         "(default: fitness, env HOMEFOLDER_PREFIX)")
    hf.add_argument("--homefolder-base-origin",
                    default=os.environ.get("HOMEFOLDER_BASE_ORIGIN", DEFAULT_HOMEFOLDER_BASE),
                    help=f"deployment that hosts the setup link (default: {DEFAULT_HOMEFOLDER_BASE}, "
                         f"env HOMEFOLDER_BASE_ORIGIN)")

    common = argparse.ArgumentParser(add_help=False, parents=[selecting])
    other = common.add_argument_group("garmin")
    other.add_argument("--api-key-file", type=Path,
                       help=f"file holding the Garmin Personal API key "
                            f"(default: env GARMIN_PERSONAL_API_KEY, then {GARMIN_KEY_FILE})")
    other.add_argument("--garmin-base-url",
                       default=os.environ.get("GARMIN_PERSONAL_API_BASE_URL", DEFAULT_BASE_URL),
                       help="use https://personal.connectapi.garmin.cn for Garmin China accounts")
    out = common.add_argument_group("output")
    detail = out.add_mutually_exclusive_group()
    detail.add_argument("-v", "--verbose", action="store_const", const=True, default=None,
                        help="a progress line per dataset, day and activity (with its id and title); "
                             "the default when stderr is a terminal")
    detail.add_argument("-q", "--quiet", dest="verbose", action="store_const", const=False,
                        help="progress as bare dots, and warnings that name no day or activity; "
                             "the default otherwise, so CI logs (public in public repositories) "
                             "don't reveal which days have data")
    out.add_argument("--debug", action="store_true", help="debug logging on stderr")
    out.add_argument("--no-progress", action="store_true",
                     help="no progress lines, only log messages")
    out.add_argument("--log-file", type=Path,
                     help="also write a debug log here (every request, timing, tracebacks; no secrets)")

    p = argparse.ArgumentParser(
        prog="garmin-export",
        description="Export your Garmin Connect data (Personal API) to plain files.",
        epilog="Dates are local: set TZ to an IANA time zone name such as America/Chicago where "
               "the machine's timezone differs (e.g. CI).",
    )
    commands = p.add_subparsers(dest="command", required=True)

    archive = commands.add_parser(
        "archive", parents=[common],
        help="full history into a local directory, reusing it as the cache",
        description="Export your whole Garmin history into DIR. Later runs fetch only what DIR "
                    "doesn't have yet, plus the most recent days, which Garmin keeps updating.",
    )
    archive.add_argument("dir", type=Path, help="archive directory")
    archive.add_argument("--since", type=parse_date,
                         help="start here instead of the discovered start of your history")
    archive.add_argument("--recent-days", type=non_negative_int, default=7,
                         help="re-fetch the last N days, including today, on every run, because Garmin "
                              "keeps updating them (default: 7)")

    sync = commands.add_parser(
        "sync", parents=[common, homefolder],
        help="stateless: the last N days, every run (for cron / GitHub Actions)",
        description="Fetch the last N days and write all of it to the destinations on every run, "
                    "keeping no state. Destinations must tolerate rewrites of identical files: "
                    "Homefolder and a local directory both do.",
    )
    sync.add_argument("--recent-days", type=positive_int, default=7,
                      help="sync the last N days, including today (default: 7)")
    sync.add_argument("--since", type=parse_date, help="first day to sync instead of --recent-days (backfill)")
    sync.add_argument("--until", type=parse_date, help="last day to sync (default: today)")
    sync.add_argument("--seal-after-days", type=positive_int, default=6,
                      help="mark a day's files final at destinations that support it (Homefolder) once the day "
                           "is this old and the device has synced since it ended; original activity files are "
                           "final at once (default: 6, the oldest day of the default window)")
    sync.add_argument("--no-seal", action="store_true", help="never mark files final")
    dest = sync.add_argument_group("destinations (at least one)")
    dest.add_argument("-o", "--out", type=Path, help="local directory")
    dest.add_argument("--homefolder-origin", default=os.environ.get("HOMEFOLDER_ORIGIN"),
                      help="tenant origin, e.g. https://you.homefolder.ai (env HOMEFOLDER_ORIGIN)")
    dest.add_argument("--homefolder-token-file", type=Path,
                      help="file holding the Homefolder bearer token (default: env HOMEFOLDER_TOKEN)")

    commands.add_parser(
        "homefolder-link", parents=[selecting, homefolder],
        help="print the link that creates the Homefolder folders and token for sync",
        description="Print a link to Homefolder where you approve a token for sync. Approving it "
                    "creates the folders for the selected datasets.",
    )
    listing = commands.add_parser("datasets", help="list dataset names",
                                  description="List dataset names, or print the manifest of every file kind "
                                              "(committed as schemas/datasets.json) with --json.")
    listing.add_argument("--json", action="store_true",
                         help="print the manifest: folders, file name patterns, finality and schema files")
    return p.parse_args(argv)


def check_timezone() -> None:
    """Warns about a TZ the C library would silently treat as UTC, shifting every day boundary."""
    tz = os.environ.get("TZ", "").lstrip(":")
    # Without a timezone database (Windows without tzdata) there is nothing to check against.
    if not tz or not zoneinfo.available_timezones():
        return
    try:
        zoneinfo.ZoneInfo(tz)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        log.warning("TZ=%r is not an IANA time zone name such as America/Chicago; "
                    "dates may be computed in UTC", tz)


def resolve_selection(spec: str) -> set[str]:
    known = {ds.name for ds in DATASETS} | set(EXTRA_SELECTIONS)
    selection: set[str] = set()
    for name in (part.strip() for part in spec.split(",")):
        if name == "all":
            selection |= known
        elif name in known:
            selection.add(name)
        elif name:
            raise SystemExit(f"Unknown dataset '{name}'. Run 'garmin-export datasets' to list them.")
    return selection


def homefolder_setup_link(args: argparse.Namespace, selection: set[str]) -> str:
    return setup_link(args.homefolder_base_origin, args.homefolder_prefix, folders(selection))


def build_sync_sinks(args: argparse.Namespace, selection: set[str]) -> list:
    sinks: list = []
    if args.out:
        sinks.append(LocalSink(args.out.expanduser()))
    if args.homefolder_origin:
        if args.homefolder_token_file:
            token = args.homefolder_token_file.expanduser().read_text().strip()
        else:
            token = os.environ.get("HOMEFOLDER_TOKEN", "").strip()
        link = homefolder_setup_link(args, selection)
        if not token:
            raise SystemExit(f"Homefolder needs a token. Approve one at\n  {link}\n"
                             f"and set it as HOMEFOLDER_TOKEN (or pass --homefolder-token-file).")
        sinks.append(HomefolderSink(args.homefolder_origin, token, args.homefolder_prefix, link))
    if not sinks:
        raise SystemExit("Nothing to write to: pass --out DIR and/or --homefolder-origin URL.")
    return sinks


def read_api_key(args: argparse.Namespace) -> str:
    if args.api_key_file:
        key = args.api_key_file.expanduser().read_text().strip()
    elif os.environ.get("GARMIN_PERSONAL_API_KEY"):
        key = os.environ["GARMIN_PERSONAL_API_KEY"].strip()
    elif GARMIN_KEY_FILE.expanduser().is_file():
        key = GARMIN_KEY_FILE.expanduser().read_text().strip()
    else:
        key = ""
    if not key:
        raise SystemExit(
            "No Garmin Personal API key. Create one at "
            "https://connect.garmin.com/app/settings/personalApiToken and put it in "
            f"GARMIN_PERSONAL_API_KEY or {GARMIN_KEY_FILE}."
        )
    return key


def print_datasets(as_json: bool = False) -> None:
    if as_json:
        print(json.dumps(manifest(), indent=2, ensure_ascii=False))
        return
    rows = [(ds.name, ds.description) for ds in DATASETS] + list(EXTRA_SELECTIONS.items())
    width = max(len(name) for name, _ in rows)
    for name, desc in rows:
        print(f"{name:<{width}}  {desc}")


def parse_date(value: str) -> date:
    if value == "today":
        return date.today()
    if value == "yesterday":
        return date.today() - timedelta(days=1)
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD, got '{value}'") from None


def positive_int(value: str) -> int:
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return n


def non_negative_int(value: str) -> int:
    n = int(value)
    if n < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return n


if __name__ == "__main__":
    sys.exit(main())
