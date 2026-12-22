# Architecture

## Data flow

```text
NAV API ──► sources/nav.py ──► JobPosting ──► filters.py ──► storage ──► scoring ──► email
            (client + adapter)  (models.py)   (+ config)    (SQLite)    (0-100)     (SMTP)
```

- **Sources** speak their API's language and convert to `JobPosting`
  (Adapter pattern). Nothing after them knows source-specific field names.
- **`JobPosting`** is an immutable Pydantic model, the shared language of the
  application.
- **Storage** remembers what was seen and sent, so every run is idempotent.

## One run (`pipeline.py`)

1. **Read** the feed from the saved position and fetch the details of every
   changed active ad. If NAV fails, the run stops and nothing is written.
2. **Save** relevant jobs, closed jobs and the new feed position in one
   transaction.
3. **Build** the digest from jobs that were not sent before. They are filtered
   again, because deadlines pass and the configuration may change.
4. **Send**, and only then record the jobs as sent.

If the process dies between sending and recording, the same jobs are sent
again (at-least-once delivery): a repeated job is better than a missed one.

Only relevant ads are stored. After changing keywords or locations, ads that
were rejected earlier are therefore not reconsidered until NAV changes them.
A malformed ad is skipped and logged; it does not stop the run.

The last feed page keeps growing and is read again on the next run. Items
older than `newest_item_at` in the sync state are skipped, which relies on the
feed being in time order (checked on 6700 live items).

## Configuration and filtering

`config.load_config()` reads `keywords.yaml`, `locations.yaml` and the
profile (`profile.local.yaml`, or `profile.example.yaml` as a fallback),
validates them with Pydantic (`extra="forbid"`, so typos are errors) and
merges them into one immutable `FilterConfig`. YAML is read with
`yaml.safe_load`, which cannot create Python objects.

`filters.JobFilter.evaluate(job, today=...)` returns a `FilterResult`:

- `decision`: `match`, `review` or `reject`
- `reasons`: human-readable explanations
- `matched_keywords`: shown in the email digest
- `notes`: eligibility findings (clearance, language, degree, experience),
  each marked as `required`, `preferred` or `unclear` based on the words in
  the sentence (`krav`, `må ha` vs. `ønskelig`, `en fordel`)

Locations match on city or municipality (not county). `locations.yaml`
can map other spellings to a preferred place (`baerum: bærum`).

Keyword matching is case-insensitive and on whole words (`utvikler` does not
match `forretningsutvikler`); a trailing `*` matches Norwegian compounds
(`senior*` matches `seniorrådgiver`).

## Storage (SQLite)

Default file: `data/jobradar.db` (Git-ignored).

### Tables

| Table | Purpose | Key constraints |
|-------|---------|-----------------|
| `jobs` | One row per job posting | `UNIQUE (source, external_id)`, `UNIQUE (url_hash)` |
| `notifications` | Which version of which job was sent on which channel | `UNIQUE (job_id, content_hash, channel)` |
| `sync_state` | Where each source's incremental sync continues (e.g. NAV feed cursor) | `source` primary key |

`jobs.data` holds the full `JobPosting` as JSON. The `status` column is the
single source of truth for a job's status.

### Identity, duplicates and updates

- **Identity:** `(source, external_id)`.
- **Duplicate:** a *different* identity with the same `url_hash`
  (SHA-256 of the normalized URL: lower-case host, no fragment, no trailing
  slash, no `utm_*` tracking parameters, sorted query). Duplicates are not
  stored.
- **Update:** same identity, different `content_hash` (SHA-256 of the
  reader-visible fields; timestamps are excluded) or a different status.
  Updates are stored, never ignored.

`upsert_job()` returns `NEW`, `UPDATED`, `UNCHANGED` or `DUPLICATE`.

### Notifications

A job is *pending* when it is active and no notification row exists for its
**current** `content_hash`:

- an unchanged job is never sent twice;
- an updated job becomes pending again (`previously_notified = True`);
- a notification is recorded only after delivery succeeded, using the content
  hash of the version that was actually sent.

### Transactions and idempotency

All writes run in transactions (`Storage.transaction()`, nested calls join the
outer one). A run saves its jobs and the new sync cursor in one transaction,
so a crash either saves the whole run or nothing, and re-running is safe.

### Closed jobs and personal data

NAV's terms require closed ads to be removed straight away and personal data
in ads to be kept no longer than needed. When a job closes, its description
(the free text where contact people can appear) is erased at once; schema
migration 2 did the same for databases created earlier. What stays is what
recognises the job again: identity, title, company, URL and hashes, so a job
that reopens unchanged is not sent twice.

### Cleaning up

`delete_inactive_older_than(cutoff)` removes inactive jobs last seen before
`cutoff`; their notification rows go with them through
`ON DELETE CASCADE`. SQLite only enforces foreign keys when
`PRAGMA foreign_keys = ON`, which `Storage` sets on every connection.

### Schema migrations

The schema version lives in `PRAGMA user_version`. Migrations are appended to
`_MIGRATIONS` in `storage.py` and applied automatically on start-up; a
database from a newer version is refused.

## Running on GitHub Actions

- `ci.yml`: on every push to `main` and every pull request, runs Ruff, the
  tests and a Docker build. It only has read access.
- `daily.yml`: on a schedule and by hand. Restores the newest database copy
  from the Actions cache, writes `profile.local.yaml` from a secret, runs
  `jobradar run` with credentials from secrets, saves the database under a
  new key and deletes the older copies (`actions: write`). The database is
  saved even if the email failed: the unsent jobs are retried next time. A
  `concurrency` group prevents two runs from starting from the same copy.
- Logs of a public repository are public. A dry run only shows summary lines,
  never the digest; GitHub masks secret values in logs.

## Scoring

The filter decides whether a job is shown, the score (0-100) decides the
order. `scoring.score_job(job, config)` is a pure function; its points come
from `config/scoring.yaml`, technologies and graduation year from the profile,
and junior/senior keywords from the filter configuration.
`tests/test_scoring.py` specifies the expected behaviour.

## Email digest

`notifications/base.py` holds the digest data, `notifications/email.py`
renders and sends it. Matches and jobs for manual review are separate
sections, each sorted by score.

- **Encryption is mandatory:** port 465 uses TLS from the start, other ports
  must complete STARTTLS before login. Certificates are always verified.
- **Ad text is untrusted:** every value is HTML-escaped, and only http(s)
  links can reach the email (enforced by `JobPosting`).
- **Data minimisation:** descriptions are never included, because they may
  name contact persons.
- **Failures are explicit:** `send_message()` returns only if every recipient
  was accepted, otherwise it raises `NotificationError`. The pipeline records
  notifications after it returns, so failed jobs stay pending.
