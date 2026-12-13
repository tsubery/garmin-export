# garmin-export

Exports your own Garmin Connect data through the
[Garmin Personal API](https://developer.garmin.com/gc-developer-program/personal/) as plain files:
one JSON file per day per dataset, and per activity one JSON plus the original `.fit` file.

Two modes:

- **`archive DIR`**: your whole history in a local directory. The directory is also the cache:
  later runs fetch only what it doesn't have yet, plus the most recent days.
- **`sync`**: stateless. Fetches the last 7 days and writes all of them on every run, to
  [Homefolder](https://homefolder.ai/llms.txt) and/or a local directory. Rewriting identical
  files is harmless there, so it can run anywhere on a schedule. Forks get a daily GitHub
  Actions job for it ([below](#github-actions)).

Every endpoint of the API is exported by default. Python 3.10+, standard library only.

garmin-export is an independent project, not affiliated with, endorsed by or supported by
Garmin. Garmin and Garmin Connect are trademarks of Garmin Ltd. or its subsidiaries.

## Setup

1. Create a Personal API key at <https://connect.garmin.com/app/settings/personalApiToken>.
   It is shown once and expires after at most a year. Store it in
   `~/.config/garmin/connect-personal-api-key` (mode 600) or export `GARMIN_PERSONAL_API_KEY`.
2. Install: `pip install .`, or run from the checkout with `PYTHONPATH=src python3 -m garmin_export`.

## Archive

```sh
garmin-export archive ~/garmin-archive
```

The first run finds where your history starts and exports everything from there. That can take
hours for years of data; interrupt it whenever you like, the next run continues. Run it again
whenever you want to catch up (e.g. daily from cron).

- **Finding the start:** the earliest of your first activity and the first day whose daily
  summary has data, probing back a year at a time until two empty years in a row. It is found
  once and saved. `--since` goes back further: only the gap is fetched.
- **Caching:** `.garmin-export.json` in the archive records the date ranges already fetched per
  dataset. The last `--recent-days` (default 7) are never recorded, so each run re-fetches them
  while Garmin is still filling them in (late syncs, sleep, HRV). A day that failed is not recorded
  either, so the next run tries it again.
- **Activities** are cached by their files. Original files are downloaded once. Details are
  re-fetched while the activity is in the recent window, so renames and notes are picked up.

To re-fetch a dataset, remove its entry from `.garmin-export.json` (or delete the file to
re-fetch everything; existing files are overwritten in place).

## Sync

```sh
export HOMEFOLDER_TOKEN=...      # from your tenant dashboard
garmin-export sync --homefolder-origin https://you.homefolder.ai            # last 7 days
garmin-export sync --homefolder-origin https://you.homefolder.ai --since 2018-01-01   # backfill
garmin-export sync --out ./garmin-data --days 3                            # local directory
```

No state is kept: every run fetches the whole window, activity files included, and writes it all.

### Homefolder integration setup (optional)

1. **[Approve a token for garmin-export](https://homefolder.ai/dashboard/permissions/request?request=template.eyJuYW1lIjoiR2FybWluIGV4cG9ydCIsImdyYW50cyI6W3sidG9waWMiOiJmaXRuZXNzL2RhaWx5LXN1bW1hcmllcyIsInNjb3BlIjoiZXhhY3QiLCJvcGVyYXRpb25zIjpbImNyZWF0ZSIsInVwZGF0ZSJdfSx7InRvcGljIjoiZml0bmVzcy9zdGVwcyIsInNjb3BlIjoiZXhhY3QiLCJvcGVyYXRpb25zIjpbImNyZWF0ZSIsInVwZGF0ZSJdfSx7InRvcGljIjoiZml0bmVzcy9zdHJlc3MiLCJzY29wZSI6ImV4YWN0Iiwib3BlcmF0aW9ucyI6WyJjcmVhdGUiLCJ1cGRhdGUiXX0seyJ0b3BpYyI6ImZpdG5lc3MvaHlkcmF0aW9uIiwic2NvcGUiOiJleGFjdCIsIm9wZXJhdGlvbnMiOlsiY3JlYXRlIiwidXBkYXRlIl19LHsidG9waWMiOiJmaXRuZXNzL3NsZWVwIiwic2NvcGUiOiJleGFjdCIsIm9wZXJhdGlvbnMiOlsiY3JlYXRlIiwidXBkYXRlIl19LHsidG9waWMiOiJmaXRuZXNzL2JvZHktYmF0dGVyeSIsInNjb3BlIjoiZXhhY3QiLCJvcGVyYXRpb25zIjpbImNyZWF0ZSIsInVwZGF0ZSJdfSx7InRvcGljIjoiZml0bmVzcy9ocnYiLCJzY29wZSI6ImV4YWN0Iiwib3BlcmF0aW9ucyI6WyJjcmVhdGUiLCJ1cGRhdGUiXX0seyJ0b3BpYyI6ImZpdG5lc3Mvdm8ybWF4Iiwic2NvcGUiOiJleGFjdCIsIm9wZXJhdGlvbnMiOlsiY3JlYXRlIiwidXBkYXRlIl19LHsidG9waWMiOiJmaXRuZXNzL3dlbGxuZXNzLWFjdGl2aXRpZXMiLCJzY29wZSI6ImV4YWN0Iiwib3BlcmF0aW9ucyI6WyJjcmVhdGUiLCJ1cGRhdGUiXX0seyJ0b3BpYyI6ImZpdG5lc3Mvd2VpZ2h0Iiwic2NvcGUiOiJleGFjdCIsIm9wZXJhdGlvbnMiOlsiY3JlYXRlIiwidXBkYXRlIl19LHsidG9waWMiOiJmaXRuZXNzL3dlaWdodC1kYWlseSIsInNjb3BlIjoiZXhhY3QiLCJvcGVyYXRpb25zIjpbImNyZWF0ZSIsInVwZGF0ZSJdfSx7InRvcGljIjoiZml0bmVzcy9oZWFydC1yYXRlIiwic2NvcGUiOiJleGFjdCIsIm9wZXJhdGlvbnMiOlsiY3JlYXRlIiwidXBkYXRlIl19LHsidG9waWMiOiJmaXRuZXNzL3VzZXItc3VtbWFyeSIsInNjb3BlIjoiZXhhY3QiLCJvcGVyYXRpb25zIjpbImNyZWF0ZSIsInVwZGF0ZSJdfSx7InRvcGljIjoiZml0bmVzcy9zcG8yIiwic2NvcGUiOiJleGFjdCIsIm9wZXJhdGlvbnMiOlsiY3JlYXRlIiwidXBkYXRlIl19LHsidG9waWMiOiJmaXRuZXNzL2hydi1yZWFkaW5ncyIsInNjb3BlIjoiZXhhY3QiLCJvcGVyYXRpb25zIjpbImNyZWF0ZSIsInVwZGF0ZSJdfSx7InRvcGljIjoiZml0bmVzcy9zbGVlcC1kZXRhaWwiLCJzY29wZSI6ImV4YWN0Iiwib3BlcmF0aW9ucyI6WyJjcmVhdGUiLCJ1cGRhdGUiXX0seyJ0b3BpYyI6ImZpdG5lc3MvbnV0cml0aW9uIiwic2NvcGUiOiJleGFjdCIsIm9wZXJhdGlvbnMiOlsiY3JlYXRlIiwidXBkYXRlIl19LHsidG9waWMiOiJmaXRuZXNzL21lbnN0cnVhbC1jeWNsZSIsInNjb3BlIjoiZXhhY3QiLCJvcGVyYXRpb25zIjpbImNyZWF0ZSIsInVwZGF0ZSJdfSx7InRvcGljIjoiZml0bmVzcy9tZW5zdHJ1YWwtZGF5Iiwic2NvcGUiOiJleGFjdCIsIm9wZXJhdGlvbnMiOlsiY3JlYXRlIiwidXBkYXRlIl19LHsidG9waWMiOiJmaXRuZXNzL2FjdGl2aXRpZXMiLCJzY29wZSI6ImV4YWN0Iiwib3BlcmF0aW9ucyI6WyJjcmVhdGUiLCJ1cGRhdGUiXX0seyJ0b3BpYyI6ImZpdG5lc3MvYWN0aXZpdHktd29ya291dHMiLCJzY29wZSI6ImV4YWN0Iiwib3BlcmF0aW9ucyI6WyJjcmVhdGUiLCJ1cGRhdGUiXX0seyJ0b3BpYyI6ImZpdG5lc3MvYWN0aXZpdHktZmlsZXMiLCJzY29wZSI6ImV4YWN0Iiwib3BlcmF0aW9ucyI6WyJjcmVhdGUiLCJ1cGRhdGUiXX0seyJ0b3BpYyI6ImZpdG5lc3MvcHJvZmlsZSIsInNjb3BlIjoiZXhhY3QiLCJvcGVyYXRpb25zIjpbImNyZWF0ZSIsInVwZGF0ZSJdfV19)** on Homefolder. Approving it creates the
   topics `fitness/sleep`, `fitness/heart-rate` and so on, and shows the token once.
2. Set `HOMEFOLDER_ORIGIN` to your tenant origin (e.g. `https://you.homefolder.ai`) and
   `HOMEFOLDER_TOKEN` to the token.

The link asks for `create` and `update`, as exact grants on each topic, and nothing else.
If you skip datasets or use another parent topic, generate a link that matches:

```sh
garmin-export homefolder-link -x menstrual-cycle,menstrual-day --homefolder-prefix health
```

Records are written with `PUT /v1/documents/{topic}/{file}`, so identical content is reported
`unchanged` and a revised day replaces its record. If a token or topic is missing, sync stops
and prints the link.

The default parent topic is `fitness`, file names start with their source
(`garmin.2026-12-10.json`). This way, an exporter for another device can then write to the same topics
without colliding, and tools reading them don't need to change. `fitness` follows the
[Portable Personal Data](https://github.com/tsubery/portable-personal-data) example layout
(`fitness/activities`, `fitness/sleep`, `fitness/nutrition`). Use `--homefolder-prefix` or
`HOMEFOLDER_PREFIX` to choose another.

### GitHub Actions

[`.github/workflows/sync.yml`](.github/workflows/sync.yml) runs `sync` daily. It does nothing
until you configure it, so forks that don't use it stay quiet. To turn it on in your fork:

1. Enable Actions in the fork's Actions tab.
2. Under Settings → Secrets and variables → Actions, add three secrets:
   `GARMIN_PERSONAL_API_KEY`, `HOMEFOLDER_TOKEN` (from [Homefolder setup](#homefolder-setup))
   and `HOMEFOLDER_ORIGIN`. The origin is a secret so that logs mask it, since it contains your
   Homefolder account name.
3. Optional variables:
   - `TZ`: your timezone, which decides what "today" is and so which days a run covers.
     Default: `America/Chicago` (US Central). See [Timezone](#timezone) for the format.
   - `GARMIN_EXCLUDE`: datasets your account doesn't use, so runs don't report them as failed.
   - `HOMEFOLDER_PREFIX`: a parent topic other than `fitness`.

"Run workflow" in the Actions tab syncs right away and accepts a different number of days.
GitHub pauses scheduled workflows in public repositories after 60 days without commits; re-enable
it in the Actions tab when that happens.

## Timezone

Garmin dates are local calendar days, and garmin-export decides what "today" is from the `TZ`
environment variable, or the machine's own timezone when `TZ` isn't set. Set `TZ` to an
[IANA time zone name](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones) in
`Area/Location` form, such as `America/Chicago`, `America/New_York`, `Europe/Berlin` or
`Asia/Tokyo`. These follow daylight saving time automatically. Avoid abbreviations such as
`CST` or `EST`: they are ambiguous, don't follow daylight saving, and an unknown name silently
falls back to UTC, so garmin-export warns when `TZ` isn't a name it recognises.

```sh
TZ=Europe/Berlin garmin-export sync --out ~/garmin
```

## Output

```
daily-summaries/garmin.2026-12-10.json
sleep/garmin.2026-12-10.json
heart-rate/garmin.2026-12-10.json
weight/garmin.2026-12-10.json                          # a list: every weigh-in that day
...
activities/garmin.2026-12-10_21876543210.json
activity-workouts/garmin.2026-12-10_21876543210.json   # only if a workout was followed
activity-files/garmin.2026-12-10_21876543210.fit
profile/garmin.settings.json                           # profile/* is overwritten each run
profile/garmin.weight-goals.json
```

File contents are the API responses as returned, only split by day. A day with no data gets no
file. `garmin-export datasets` lists every dataset. `-d` picks datasets and `-x` skips some, in
both modes, e.g. `-x menstrual-cycle,menstrual-day`.

## Behaviour

- **Auth:** the API key is exchanged for a bearer token (valid up to 24h), kept in memory only.
- **Requests:** range endpoints are fetched in windows within each endpoint's documented limit
  (28/31/364/365 days) and split by date. Per-day endpoints (`heart-rate`, `spo2`, `nutrition`,
  …) cost one request per day each, 8 per day of history in total.
- **Best effort:** 429/5xx are retried with backoff (honouring `Retry-After`). A Garmin 404 means
  "no data". A request that still fails costs only what it covered. 5 failures in a row end that
  dataset for the run, so a feature your account lacks costs a few requests, not one per day of
  history. Other datasets carry on; the exit code is 1 if anything failed. To stop features you
  don't use from failing every run, skip them with `-x`.
- **Destinations:** failing to write (disk, Homefolder) stops the run with exit code 2, since
  carrying on would lose data silently.

`docs/garmin-personal-openapi.json` is the API spec, extracted from Garmin's Swagger page.

## Development

```sh
PYTHONPATH=src python3 -m unittest discover -s tests
```

The end-to-end tests run the CLI against a local fake of both the Garmin and Homefolder APIs.
[llms.txt](llms.txt) is the map of the code, its invariants and its debugging aids, written for
coding assistants and useful to people too.

## License

[MIT](LICENSE)
