# JobRadar

JobRadar is a command-line tool that collects junior and graduate software
developer job postings in Norway from **official job APIs**, filters and
scores them against configurable preferences, and sends a daily email digest.

> Status: early development (Phase 8 of 11: complete pipeline).

## Planned features

- Fetch postings from NAV Arbeidsplassen (`pam-stilling-feed`), later
  Jobbnorge and SmartRecruiters
- Normalize postings into one common data model
- Detect duplicate, updated and inactive postings
- Filter by keywords and location, then score relevant jobs
- Store results in SQLite
- Send a daily HTML email digest via SMTP
- Run automatically every day with GitHub Actions

JobRadar only uses official APIs. It does not scrape LinkedIn, FINN.no or any
other website.

## Requirements

- Python 3.12
- [uv](https://docs.astral.sh/uv/)

## Getting started

```bash
git clone <your-repo-url> jobradar
cd jobradar
uv sync
uv run jobradar --help
uv run jobradar --version
```

## Configuration

JobRadar is meant to be cloned and used by anyone. All preferences live in
YAML files, all secrets in environment variables.

| File | Committed | Purpose |
|------|-----------|---------|
| `config/keywords.yaml` | yes | Junior, software and senior keywords; eligibility rules |
| `config/locations.yaml` | yes | Preferred locations and remote-work patterns |
| `config/scoring.yaml` | yes | Points used to rank jobs |
| `config/profile.example.yaml` | yes | Template for your personal profile |
| `config/profile.local.yaml` | **no** (Git-ignored) | Your personal profile |
| `.env` | **no** (Git-ignored) | Tokens and SMTP credentials |

Set up your own profile:

```bash
cp config/profile.example.yaml config/profile.local.yaml
# edit locations, graduation date, Norwegian level, technologies...
```

If `profile.local.yaml` does not exist, the example profile is used.
`JOBRADAR_CONFIG_DIR` and `JOBRADAR_PROFILE` point to other locations.

Each job is classified as **match**, **review** (relevant but uncertain, e.g.
security clearance or no junior signal) or **reject**, always with a reason.
The rules are described in [`src/jobradar/filters.py`](src/jobradar/filters.py).

You need your own NAV API token for regular use; the public token is for
experiments only. See [docs/nav-api.md](docs/nav-api.md).

## Usage

```bash
cp .env.example .env          # then add your NAV_TOKEN and SMTP settings

# Fetch new jobs, store the relevant ones and email a digest
uv run --env-file .env jobradar run

# The same, but only preview the email (the jobs stay unsent)
uv run --env-file .env jobradar run --dry-run

uv run jobradar list          # stored open jobs, best score first
uv run jobradar stats         # counts, last sync and last email
```

The first run looks 24 hours back (`--since-hours`); later runs continue where
the previous one stopped. An unchanged job is never sent twice, and no email
is sent when there is nothing new. Data is stored in `data/jobradar.db`
(`--db` or `JOBRADAR_DB`).

Inspect the NAV feed without storing anything:

```bash
uv run --env-file .env jobradar fetch --since-hours 24

# Development only: use NAV's rotating public token instead
uv run jobradar fetch --public-token --since-hours 2

# Also fetch, normalize and filter the full ads (one request per listed ad)
uv run jobradar fetch --public-token --since-hours 2 --show 5 --details
```

Check the email settings with a sample digest (made-up jobs):

```bash
# Print the email and save data/email-preview.html, send nothing
uv run jobradar test-email --dry-run

# Send it, using the SMTP settings in .env
uv run --env-file .env jobradar test-email
```

Gmail needs `smtp.gmail.com`, port 587 and an
[app password](https://myaccount.google.com/apppasswords).

See [docs/nav-api.md](docs/nav-api.md) for how the NAV feed behaves and
[docs/architecture.md](docs/architecture.md) for the data flow and database
design.

## Development

```bash
uv run pytest            # run the test suite
uv run ruff check .      # lint
uv run ruff format .     # format the code
```

Copy `.env.example` to `.env` for local credentials. The `.env` file and
`config/profile.local.yaml` are Git-ignored and must never be committed.

## Project structure

```text
src/jobradar/       application package
  cli.py            Typer command-line interface
  config.py         environment variables and YAML configuration
  filters.py        match / review / reject rules
  scoring.py        job ranking (0-100)
  models.py         JobPosting domain model (Pydantic)
  pipeline.py       one complete run: sync, store, build and send the digest
  logging_config.py structured logging (structlog)
  storage.py        SQLite storage, deduplication, notification history
  text.py           HTML-to-text helper
  sources/nav.py    NAV pam-stilling-feed client and normalizer
  notifications/    email digest: content, HTML and SMTP delivery
tests/              pytest test suite (offline only)
  fixtures/         sanitized sample API responses
config/             YAML configuration (keywords, locations, profile)
data/               local runtime data such as the SQLite database (ignored)
docs/               design and API integration notes
```
