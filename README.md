# JobRadar

[![CI](https://github.com/akadrkoc/jobradar/actions/workflows/ci.yml/badge.svg)](https://github.com/akadrkoc/jobradar/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**A daily email with the new junior developer jobs in Norway that fit you.**

JobRadar reads NAV's official job feed every morning, keeps the software jobs
that suit a junior developer or recent graduate, scores them against your
profile and emails you only what is new. It runs for free on GitHub Actions,
so your computer can stay off.

<p align="center">
  <img src="docs/images/email-digest.png" alt="Example digest with made-up jobs" width="480">
  <br><em>An example digest (made-up jobs).</em>
</p>

## Features

- **Official data only:** NAV Arbeidsplassen's job feed. No scraping of
  LinkedIn, FINN.no or any other site.
- **Incremental sync:** each run continues where the previous one stopped and
  follows ads that are updated or closed.
- **Explainable filtering:** every job is a *match*, *review* or *reject*,
  always with a reason (location, seniority, security clearance...).
- **Scoring 0-100:** junior signals, your technologies and your graduation
  year, with weights in YAML.
- **Never twice, never lost:** an unchanged job is never sent twice, an
  updated one is sent again, and a failed email is retried on the next run.
- **Yours to configure:** all preferences in YAML, all secrets in environment
  variables. Fork it and use your own profile.
- **Tested and automated:** 400+ offline tests, CI on every pull request, a
  daily GitHub Actions run and a Docker image.

## How it works

```mermaid
flowchart LR
    nav["NAV job feed"] --> client["NAV client<br>(sync, retries)"]
    client --> model["JobPosting<br>(common model)"]
    model --> filter["Filter<br>match / review / reject"]
    filter --> db[("SQLite<br>jobs, sent emails,<br>feed position")]
    db --> score["Scoring<br>0-100"]
    score --> email["HTML email<br>(TLS)"]
    actions["GitHub Actions<br>every morning"] -.-> client
```

1. **Read** the changes in the feed since the last run, with the full ad for
   each new or changed one.
2. **Save** the relevant jobs, the closed jobs and the new feed position in
   one transaction: a crash saves all of it or nothing.
3. **Build** the digest from the jobs that were not sent before.
4. **Send** it, and only then mark the jobs as sent.

More detail: [docs/architecture.md](docs/architecture.md) and
[docs/nav-api.md](docs/nav-api.md).

## Quick start

You need Python 3.12, [uv](https://docs.astral.sh/uv/), a
[NAV API token](docs/nav-api.md#tokens) and an email account that can send
over SMTP (for Gmail: an [app password](https://myaccount.google.com/apppasswords)).

```bash
git clone https://github.com/akadrkoc/jobradar.git
cd jobradar
uv sync

cp .env.example .env                                    # add your token and SMTP settings
cp config/profile.example.yaml config/profile.local.yaml  # your preferences

uv run --env-file .env jobradar test-email   # check the email settings
uv run --env-file .env jobradar run --dry-run  # fetch and preview, send nothing
uv run --env-file .env jobradar run            # fetch and send your first digest
```

The first run looks 24 hours back (`--since-hours`) and takes a minute or
two; later runs only read what changed.

## Usage

| Command | What it does |
|---------|--------------|
| `jobradar run` | Fetch new jobs, store the relevant ones and email a digest |
| `jobradar run --dry-run` | The same, but only preview the email; the jobs stay unsent |
| `jobradar list` | Stored open jobs, best score first |
| `jobradar stats` | Counts, last sync and last email |
| `jobradar fetch` | Inspect the NAV feed without storing anything |
| `jobradar test-email` | Send a sample digest (`--dry-run` saves `data/email-preview.html`) |

Commands that call NAV or send email need the settings in `.env`, so run them
as `uv run --env-file .env jobradar ...`. The database is
`data/jobradar.db` (`--db` or `JOBRADAR_DB`). For experiments without your
own token, `fetch` and `run` accept `--public-token` (NAV's rotating token,
meant for development only).

## Configuration

All preferences live in YAML files and all secrets in environment variables.

| File | Committed | Purpose |
|------|-----------|---------|
| `config/keywords.yaml` | yes | Junior, software and senior keywords; eligibility rules |
| `config/locations.yaml` | yes | Preferred locations and remote-work patterns |
| `config/scoring.yaml` | yes | Points used to rank jobs |
| `config/profile.example.yaml` | yes | Template for your personal profile |
| `config/profile.local.yaml` | **no** (Git-ignored) | Your profile: places, graduation date, technologies... |
| `.env` | **no** (Git-ignored) | NAV token and SMTP settings |

If `profile.local.yaml` does not exist, the example profile is used.
`JOBRADAR_CONFIG_DIR` and `JOBRADAR_PROFILE` point to other locations. The
rules are described in [docs/architecture.md](docs/architecture.md#configuration-and-filtering).

Too many *review* jobs? Set `require_junior_signal: true` under `filters:` in
your profile to drop jobs that never mention junior, graduate or trainee.

## Run it every day on GitHub Actions

The *Daily digest* workflow runs `jobradar run` every morning (04:37 UTC) and
emails you the new jobs.

1. Fork the repository (or push it to your own account).
2. Add your settings as repository secrets, in *Settings → Secrets and
   variables → Actions* or with the [GitHub CLI](https://cli.github.com/):

   ```bash
   gh secret set -f .env                                            # NAV_TOKEN, SMTP_*, EMAIL_*
   gh secret set JOBRADAR_PROFILE_YAML < config/profile.local.yaml  # optional
   ```

3. Start it once by hand: *Actions → Daily digest → Run workflow*. Tick
   *Dry run* to try it without sending email.

The database is kept between runs in the GitHub Actions cache, which cannot
be downloaded from outside the repository's workflows; only the newest copy
is kept. If GitHub drops the cache (after 7 days without a run), the next run
starts again from the last 24 hours: a few jobs may come twice, none are lost.

Good to know:

- GitHub may start scheduled runs late, and pauses them in a public
  repository after 60 days without activity (re-enable them on the *Actions*
  page).
- Use either the workflow or a local `jobradar run` for your daily digest.
  They keep separate databases, so using both sends some jobs twice.

## Docker

```bash
docker build -t jobradar .
docker run --rm --env-file .env -v "$PWD/data:/app/data" \
  -v "$PWD/config/profile.local.yaml:/app/config/profile.local.yaml:ro" \
  jobradar run --dry-run
```

The image runs as a non-root user and contains no secrets or personal
settings; they are passed in at run time.

## Design decisions

| Decision | Why |
|----------|-----|
| A change feed with a saved position instead of a daily full search | Reads only what changed and sees ads being updated or closed. |
| Jobs and feed position saved in one transaction | A crash can never lose a job or skip part of the feed. |
| Mark jobs as sent only after the email was accepted | A failed email is retried. The price: a crash right after sending may send a job twice (*at-least-once*), which is better than missing it. |
| Filtering with reasons instead of a single yes/no | Uncertain jobs (no junior signal, security clearance) are shown for review rather than silently dropped, and every decision can be explained. |
| Scoring as a pure function with weights in YAML | Easy to test, to explain and to tune without changing code. |
| SQLite in the Actions cache, not committed to Git | Git history never forgets; closed ads must disappear (NAV's terms). |
| The email client is passed into the pipeline | Tests use a fake mailbox; `--dry-run` simply passes none. |

## Data sources and terms of use

| Source | Status |
|--------|--------|
| [NAV Arbeidsplassen](https://navikt.github.io/pam-stilling-feed/) (`pam-stilling-feed`) | Used, with a personal token from NAV |
| Jobbnorge | Not used yet: it has a public API, but no published terms. Permission has been requested. |
| FINN.no | Not used and never scraped. Permission for official access has been requested. |
| SmartRecruiters | Not used: its Posting API is meant for each company's own career site and can only be searched one company at a time. |

How JobRadar follows [NAV's terms](https://arbeidsplassen.nav.no/vilkar-api):

- Updated ads are updated on the next run; closed ads are never sent, and
  their description is erased at once.
- Apply links lead directly to the original ad or application form.
- Contact person lists are never stored, and closed jobs are deleted after 90
  days.

## Security and privacy

- Secrets come only from environment variables or GitHub Secrets and are
  never logged. `.env` and your profile are Git-ignored and kept out of the
  Docker image.
- The NAV token is only ever sent to NAV's own host.
- Email requires TLS with certificate checks; ad text is HTML-escaped; links
  must be `http(s)`.
- SQL uses parameters only; YAML is read with `safe_load`.
- Workflows have the least permissions they need, and third-party actions
  are pinned to a commit.
- The public logs of the daily run show counts, never job details.

## Known limitations

- Only jobs that pass the filter are stored. After you change keywords or
  locations, earlier rejected jobs come back only if NAV updates them.
- The scoring weights are a starting point, not tuned on months of data.
- Only NAV so far; ads that are not on NAV are missed.

## Development

```bash
uv run pytest            # offline tests: no real API or SMTP calls
uv run ruff check .      # lint
uv run ruff format .     # format
```

Tests use saved JSON fixtures with made-up content, an in-memory fake NAV
feed and a fake SMTP server. CI runs the same checks and builds the Docker
image on every pull request.

## Project structure

```text
.github/workflows/  CI (lint, tests, Docker build) and the daily run
Dockerfile          container image (non-root, no secrets inside)
src/jobradar/
  cli.py            Typer command-line interface
  pipeline.py       one complete run: sync, store, build and send the digest
  sources/nav.py    NAV feed client and normalizer
  models.py         JobPosting, the common data model (Pydantic)
  filters.py        match / review / reject rules
  scoring.py        job ranking (0-100)
  storage.py        SQLite storage, deduplication, notification history
  notifications/    email digest: content, HTML and SMTP delivery
  config.py         environment variables and YAML configuration
  logging_config.py structured logging (structlog)
  text.py           HTML-to-text helper
tests/              pytest suite and sample API responses
config/             YAML configuration
docs/               architecture and NAV API notes
```

## License

[MIT](LICENSE). The job ads belong to their publishers; NAV's
[terms of use](https://arbeidsplassen.nav.no/vilkar-api) apply to the data.
