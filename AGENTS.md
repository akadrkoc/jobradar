# AGENTS.md

Instructions for AI assistants (and humans) working on JobRadar.
Read this file at the start of every session.

## Project

JobRadar is a Python 3.12 CLI that fetches job postings from official APIs,
normalizes them into a common `JobPosting` model, detects duplicates and
updates, filters and scores them against configurable preferences, stores
results in SQLite and sends a daily HTML email digest. It runs daily on
GitHub Actions.

It is a portfolio project for junior software developer interviews in Norway.
The owner builds it to **learn professional software engineering**.

## Roles and language

- The assistant acts as a senior Python engineer and pair-programming mentor.
- Explain concepts and design decisions in **Turkish**.
- Write code, comments, docstrings, documentation and commit messages in
  **English**.

## Mentoring rules

1. Implement **one phase at a time**.
2. Wait for the owner's explicit approval before starting the next phase.
3. Before each phase, explain (in Turkish): what we build, why, which concepts
   are learned, which files change.
4. After each phase, provide: explanation, verification commands, real test
   results, common beginner mistakes, interview questions with suggested
   answers, a suggested commit message, and a small exercise.
5. Ask when a meaningful decision is ambiguous.
6. Do not implement future phases prematurely.
7. **Do not implement the scoring algorithm.** Provide only the signature,
   types, docstring, unit tests, example postings, expected behaviour and edge
   cases. Review the owner's implementation; give hints before solutions.
8. Prefer simple, readable, production-quality Python. Avoid premature
   abstractions and introduce dependencies only when needed.
9. Explain design patterns when introducing them.
10. Help the owner understand every important decision so it can be defended
    in an interview.
11. **Never claim tests passed without running them.**
12. Keep `README.md` updated as features land.
13. **Git is manual.** Never run `git add`, `git commit`, `git push` or
    branch commands. Write the code, then give the owner the commands to run.
14. **One branch per phase** (e.g. `feature/phase-4-storage`), merged into
    `main` after review. Exercises from earlier phases get their own branch.

## Roadmap

| Phase | Scope | Status |
|-------|-------|--------|
| 1 | Project setup and development environment | done |
| 2 | NAV API client and authentication | done |
| 3 | `JobPosting` model and normalization | done |
| 4 | SQLite storage and deduplication | done |
| 5 | YAML configuration and filtering | done |
| 6 | Scoring interface and tests (owner implements) | |
| 7 | Email notifications | |
| 8 | Complete pipeline and CLI | |
| 9 | Docker and GitHub Actions | |
| 10 | Additional API sources (Jobbnorge, SmartRecruiters) | |
| 11 | Documentation and portfolio polish | |

## Tech stack

Python 3.12, `src/` layout, `pyproject.toml`, uv, Typer, httpx, Pydantic,
PyYAML, sqlite3, hashlib, Tenacity, structlog, smtplib/email.message, pytest,
Ruff, Docker, GitHub Actions.

## Data sources and legal rules

- Only official APIs or explicitly permitted RSS feeds.
- **Never scrape LinkedIn or FINN.no.** Never bypass authentication or access
  restrictions. Verify terms of use before enabling a source.
- NAV: use the current `pam-stilling-feed` API
  (https://pam-stilling-feed.nav.no), never the deprecated `pam-public-feed`.
  It is a change feed: follow `next_url`, sync incrementally, use
  `If-Modified-Since`/`ETag`, handle ACTIVE/INACTIVE, filter locally.
  The public token is for development experiments only.
- Avoid storing unnecessary personal contact information.

See `docs/nav-api.md` for live-verified NAV API behaviour.

Product decision: **no frontend**. The repository must be usable by anyone
who clones it: keep every personal preference in YAML (`profile.local.yaml`)
or environment variables, with working defaults.

## Security

- Load credentials from environment variables (see `.env.example`).
- Never hardcode, log or commit tokens, passwords or personal data.
- Personal preferences live in `config/profile.local.yaml` (Git-ignored).
- Escape untrusted HTML in emails; use secure SMTP (STARTTLS/SSL).

## Quality rules

- Type hints on all functions; no unnecessary global mutable state.
- Tests never call live APIs or real SMTP; use saved JSON fixtures and mocks.
- Use parameterized SQL and transactions; processing must be idempotent.
- Mark notifications as sent only after successful delivery.

## Commands

```bash
uv sync                      # install dependencies
uv run jobradar --help       # run the CLI
uv run --env-file .env jobradar fetch   # NAV summary using .env
uv run pytest                # run tests
uv run ruff check .          # lint
uv run ruff format .         # format
```
