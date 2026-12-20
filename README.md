# JobRadar

JobRadar is a command-line tool that collects junior and graduate software
developer job postings in Norway from **official job APIs**, filters and
scores them against configurable preferences, and sends a daily email digest.

> Status: early development (Phase 4 of 11: SQLite storage).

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

## Usage

Read recent changes from NAV Arbeidsplassen and print a summary
(nothing is stored yet):

```bash
cp .env.example .env          # then add your NAV_TOKEN
uv run --env-file .env jobradar fetch --since-hours 24

# Development only: use NAV's rotating public token instead
uv run jobradar fetch --public-token --since-hours 2

# Also fetch and normalize the full ads (one extra request per listed ad)
uv run jobradar fetch --public-token --since-hours 2 --show 5 --details
```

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
  config.py         environment-based configuration
  models.py         JobPosting domain model (Pydantic)
  storage.py        SQLite storage, deduplication, notification history
  text.py           HTML-to-text helper
  sources/nav.py    NAV pam-stilling-feed client and normalizer
tests/              pytest test suite (offline only)
  fixtures/         sanitized sample API responses
config/             YAML configuration (added in later phases)
data/               local runtime data such as the SQLite database (ignored)
docs/               design and API integration notes
```
