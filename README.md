# garmin-export

[![CI](https://github.com/tsubery/garmin-export/actions/workflows/ci.yml/badge.svg)](https://github.com/tsubery/garmin-export/actions/workflows/ci.yml)

**Own your Garmin data, automatically, every day.**

> [!IMPORTANT]
> Garmin is a registered trademark of Garmin Ltd. or its subsidiaries. This project is an independent, open-source tool and is not affiliated with, endorsed by, sponsored by, or approved by Garmin Ltd.

garmin-export backs up everything from [Garmin Connect official Personal API](https://developer.garmin.com/gc-developer-program/personal/): sleep, HRV, stress,
Body Battery, heart rate, SpO2, VO2 Max, weight and body composition, nutrition, and every activity
with its original `.fit` file. It signs in with an API key you create and can revoke, not your
password, so it doesn't break when Garmin changes its website login.

Send your data wherever you want it:

- **A local folder:** A complete or incremental archive of your whole history as plain files.
  Interrupt it any time, run it again from cron, and it fetches only what's new.
- **[homefolder.ai](https://homefolder.ai):** A personal data store where the apps and AI
  assistants you choose can read your health data, each with its own scoped token.
- **Any S3-compatible bucket:** AWS S3, Cloudflare R2, Backblaze B2, Wasabi, MinIO. Storage you
  already control.

**Daily backups in 2 minutes.** Fork this repository, add your Garmin key and a destination as
secrets, and the included [GitHub Actions workflow](#github-actions) syncs the last 7 days of data every morning.

### Developer Friendly

- **Zero dependencies:** Python 3.10+ standard library only.
- **Plain files:** One JSON file per dataset per day, the original file per activity. Load them
  into pandas or DuckDB, query them with `jq`, or hand them to an LLM.
- **Complete:** Every endpoint the Personal API documents is exported by default.
- **Robust:** Retries with backoff, honours rate limits, and one failing dataset never stops the
  others.
- **Easy to hack on:** End-to-end tests against a fake Garmin API, and an [llms.txt](llms.txt)
  that gets your coding assistant up to speed in seconds.

## Quick start

```sh
pip install git+https://github.com/tsubery/garmin-export
export GARMIN_PERSONAL_API_KEY=...   # create one at https://connect.garmin.com/app/settings/personalApiToken
garmin-export archive ~/garmin-archive
```

## Why another Garmin exporter?

Most Garmin export tools sign in with your Garmin password through the internal login that Garmin's
website uses, then call undocumented internal endpoints. Garmin added login protections in 2026
that broke them.

The trade-off: The Personal API covers less than the internal endpoints did. Training readiness,
training status and load, race predictions, gear, badges, courses and the workout library aren't
available at the moment. garmin-export doesn't export them. `garmin-export datasets` lists what it does export.
I'll do my best to add datasets as they become available, contributions welcome.

## Modes

- **`archive DIR`**: Your whole history in a local directory. The directory is also the cache:
  Later runs fetch only what it doesn't have yet, plus the most recent days.
- **`sync`**: Stateless. Fetches the last 7 days and writes all of them on every run, to one of the supported destinations.

## Setup

1. Create a Personal API key at <https://connect.garmin.com/app/settings/personalApiToken>.
   It is shown once and expires after at most a year. Store it in
   `~/.config/garmin/connect-personal-api-key` (mode 600) or as `GARMIN_PERSONAL_API_KEY` environment variable.
2. Install: `pip install git+https://github.com/tsubery/garmin-export`, or `pip install .` from a
   checkout, or run a checkout directly with `PYTHONPATH=src python3 -m garmin_export`.

## Archive

```sh
garmin-export archive ~/garmin-archive
```

The first run finds where your history starts and exports everything from there. That can take
hours for years of data; interrupt it whenever you like, the next run continues. Run it again
whenever you want to catch up (e.g. daily from cron).

- **Finding the start:** The earliest of your first activity and the first day whose daily
  summary has data, probing back a year at a time until two empty years in a row. It is found
  once and saved. `--since` goes back further: Only the gap is fetched.
- **Caching:** `.garmin-export.json` in the archive records the date ranges already fetched per
  dataset. The last `--recent-days` (default 7, including today) are never recorded, so each run
  re-fetches them while Garmin is still filling them in (late syncs, sleep, HRV). A day that failed is not recorded
  either, so the next run tries it again.
- **Activities** are cached by their files. Original files are downloaded once. Details are
  re-fetched while the activity is in the recent window, so renames and notes are picked up.

To re-fetch a dataset, remove its entry from `.garmin-export.json` (or delete the file to
re-fetch everything; existing files are overwritten in place).

## Sync

```sh
garmin-export sync --out ./garmin-data                                      # last 7 days
garmin-export sync --out ./garmin-data --recent-days 3
garmin-export sync --homefolder-origin https://you.homefolder.ai            # needs HOMEFOLDER_TOKEN
garmin-export sync --homefolder-origin https://you.homefolder.ai --since 2018-01-01   # backfill
```

No state is kept: Every run fetches the whole window, activity files included, and writes it all.

### Homefolder

1. **[Approve a token for garmin-export](https://homefolder.ai/dashboard/permissions/request?name=Garmin+export&authorization_details=%5B%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fdaily-summaries%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fsteps%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fstress%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fhydration%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fsleep%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fbody-battery%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fhrv%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fvo2max%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fwellness-activities%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fweight%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fweight-daily%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fheart-rate%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fuser-summary%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fspo2%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fhrv-readings%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fsleep-detail%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fnutrition%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fmenstrual-cycle%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fmenstrual-day%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Factivities%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Factivity-workouts%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Factivity-files%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%2C%7B%22type%22%3A%22homefolder_folder%22%2C%22folder%22%3A%22fitness%2Fprofile%22%2C%22actions%22%3A%5B%22create%22%2C%22modify%22%5D%7D%5D)** on Homefolder. Approving it creates the
   folders `fitness/sleep`, `fitness/heart-rate` and so on, and shows the token once.
2. Set `HOMEFOLDER_ORIGIN` to your tenant origin (e.g. `https://you.homefolder.ai`) and
   `HOMEFOLDER_TOKEN` to the token.

The link requests `create` and `modify` on each selected folder. The token cannot list or read
documents. It can replace, finalize or delete provisional documents. Final documents stay protected.
If you skip datasets or use another parent folder, generate a matching link:

```sh
garmin-export homefolder-link -x menstrual-cycle,menstrual-day --homefolder-prefix health
```

Records are written with `PUT /v1/documents/{folder}/{file}`, so identical content is reported
`unchanged` and a revised day replaces its record. If a token or folder is missing, sync stops
and prints the link.

**Sealing.** Files that Garmin has stopped changing are sent with `Final: true`, which makes them
immutable in Homefolder. Neither a leaked token nor a buggy later run can then rewrite your
history; at worst they can touch the last few days. Original activity files are final as soon as
they are written. A day's files are final once the day is 6 days old (the oldest day of the
default window, so the daily sync has already picked up any revisions) and your device has synced
since the day ended, according to the last sync time in Garmin's daily summary (`user-summary`).
A watch that hasn't synced for a while leaves its days provisional, so data it uploads later can
still replace them. Without `user-summary` in the selection, only original files are sealed.
If Garmin revises a day after it was sealed, the sealed version is kept and the run's summary
counts it as `kept-sealed`. `--seal-after-days N` changes the age; `--no-seal` turns sealing off.
Sealed documents are plain files on the Homefolder server, so the owner can still fix one by hand.

The default parent folder is `fitness`, file names start with their source
(`garmin.2026-12-10.json`). This way, an exporter for another device can then write to the same folders
without colliding, and tools reading them don't need to change. `fitness` follows the
[Portable Personal Data](https://github.com/tsubery/portable-personal-data) example layout
(`fitness/activities`, `fitness/sleep`, `fitness/nutrition`). Use `--homefolder-prefix` or
`HOMEFOLDER_PREFIX` to choose another.

### S3-compatible bucket

garmin-export writes to a local folder, and a standard tool copies that folder to the bucket. The
[GitHub Actions workflow](#github-actions) does this for you with the AWS CLI. On your own
machine, use the AWS CLI or [rclone](https://rclone.org) after any run:

```sh
garmin-export archive ~/garmin-archive && aws s3 sync ~/garmin-archive s3://my-bucket/garmin
garmin-export sync --out ./garmin-data && rclone copy ./garmin-data r2:my-bucket/garmin
```

Never pass `--delete` after a `sync`: Its folder holds only the last few days, while the bucket
holds your history. For services other than AWS, pass the endpoint and region:

| Service       | Endpoint URL                                   | Region                      |
|---------------|------------------------------------------------|-----------------------------|
| AWS S3        | (none)                                          | the bucket's, e.g. `eu-west-1` |
| Cloudflare R2 | `https://<account-id>.r2.cloudflarestorage.com` | `auto`                      |
| Backblaze B2  | `https://s3.<region>.backblazeb2.com`          | e.g. `us-west-004`          |
| Wasabi        | `https://s3.<region>.wasabisys.com`            | e.g. `us-east-1`            |
| MinIO         | your server's URL                              | `us-east-1`                 |

The key needs only to list the bucket and put objects (`s3:ListBucket` and `s3:PutObject` on AWS;
an "Object Read & Write" token for that bucket on R2; a key restricted to the bucket on B2).

### GitHub Actions

[`.github/workflows/sync.yml`](.github/workflows/sync.yml) runs `sync` daily. It does nothing
until you configure a destination, so forks that don't use it stay quiet. To turn it on in your
fork:

1. Enable Actions in the fork's Actions tab.
2. Under Settings → Secrets and variables → Actions, add the secret `GARMIN_PERSONAL_API_KEY`.
3. Add secrets for one destination or both:
   - **Homefolder:** `HOMEFOLDER_ORIGIN` and `HOMEFOLDER_TOKEN` (from [Homefolder](#homefolder)).
   - **Bucket:** `S3_DESTINATION` (`s3://bucket/optional/prefix`), `AWS_ACCESS_KEY_ID`,
     `AWS_SECRET_ACCESS_KEY`, and for services other than AWS `S3_ENDPOINT_URL` (see the
     [table](#s3-compatible-bucket)).

   The origin, bucket and endpoint are secrets rather than variables so that logs mask them:
   They name your accounts.
4. Optional variables:
   - `TZ`: Your timezone, which decides what "today" is and so which days an activity covers.
     Default: `America/Chicago` (US Central). See [Timezone](#timezone) for the format.
   - `GARMIN_EXCLUDE`: Datasets your account doesn't use, so runs don't report them as failed.
   - `HOMEFOLDER_PREFIX`: A parent folder. Default is `fitness`.
   - `S3_REGION`: The bucket's region. Default: `us-east-1`; R2 uses `auto`.
   - `DEBUG_CI`: `true` for detailed logs (`--verbose --debug`) when something goes wrong.
     Otherwise the log shows only a dot per request, warnings and totals, since logs of a public
     repository are public too. Detailed logs name days and activities, so delete the variable
     when you're done.

Manual "Run workflow" in the Actions tab syncs right away and accepts a number of days as input.
Each run uploads the previous 7 (or manual input) days again (typically a few hundred small files),
and never deletes anything from the destination. If the bucket keeps versions, a lifecycle rule that
expires old versions keeps it from growing. GitHub pauses scheduled workflows in public repositories
after 60 days without commits; re-enable it in the Actions tab when that happens.

## Timezone

Garmin dates are local calendar days, and garmin-export decides what "today" is from the `TZ`
environment variable, or the machine's own timezone when `TZ` isn't set. Set `TZ` to an
[IANA time zone name](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones) in
`Area/Location` form, such as `America/Chicago`, `America/New_York`, `Europe/Berlin` or
`Asia/Tokyo`. These follow daylight saving time automatically.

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
file. [`schemas/datasets.json`](schemas/datasets.json) lists every kind of file with its folder, file name
pattern and when it becomes final, and links a JSON Schema for each, generated from Garmin's API spec
(for example [`schemas/sleep.schema.json`](schemas/sleep.schema.json)). Tools and LLMs can read them
without running anything. `garmin-export datasets` lists every dataset. `-d` picks datasets and `-x` skips some, in
both modes, e.g. `-x menstrual-cycle,menstrual-day`.

## Behaviour

- **Auth:** The API key is exchanged for a bearer token (valid up to 24h), kept in memory only.
- **Requests:** Range endpoints are fetched in windows within each endpoint's documented limit
  (28/31/364/365 days) and split by date. Per-day endpoints (`heart-rate`, `spo2`, `nutrition`,
  …) cost one request per day each, 8 per day of history in total.
- **Best effort:** 429/5xx are retried with backoff (honouring `Retry-After`). A Garmin 404 means
  "no data". A request that still fails costs only what it covered. 5 failures in a row end that
  dataset for the run, so a feature your account lacks costs a few requests, not one per day of
  history. Other datasets carry on; the exit code is 1 if anything failed. To stop features you
  don't use from failing every run, skip them with `-x`.
- **Destinations:** Failing to write (disk, Homefolder) stops the run with exit code 2, since
  carrying on would lose data silently.
- **Output:** In a terminal: One progress line per dataset, day and activity on stderr (activities
  with their id and title), with a dot per request. Elsewhere (cron, CI): Only a dot per request,
  plus warnings and the totals, with no days, ids or titles. Which days have data says something
  about you, and Actions logs of a public repository are public. `-v` gives the detailed lines
  anyway, `-q` gives the dots in a terminal. `--debug` adds every request to stderr, and
  `--log-file FILE` writes that debug log to a file; both include days and activity URLs.
  `--no-progress` leaves only log messages.

`docs/garmin-personal-openapi.json` is the API spec, extracted from Garmin's Swagger page.

## Development

```sh
pip install -e '.[test,coverage,lint]'
python -m unittest discover -s tests
coverage run -m unittest discover -s tests && coverage report   # CI fails below 85% branch coverage
ruff check .
```

The end-to-end tests run the CLI against a local fake of both the Garmin and Homefolder APIs. CI runs lint, then the tests on Python 3.15 against the installed package with the coverage
gate; Dependabot keeps the pinned tools and actions current. `schemas/` is generated: after changing what
is written, run `PYTHONPATH=src python3 tools/generate_schemas.py`, and the tests check the end-to-end
output against it. [llms.txt](llms.txt) maps the code, its invariants and its output for coding
assistants, and is useful to people too.

## License

[MIT](LICENSE)
