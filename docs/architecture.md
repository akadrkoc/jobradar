# Architecture

## Data flow

```text
NAV API ──► sources/nav.py ──► JobPosting ──► filters ──► scoring ──► storage ──► email
            (client + adapter)  (models.py)   (Phase 5)  (Phase 6)  (SQLite)   (Phase 7)
```

- **Sources** speak their API's language and convert to `JobPosting`
  (Adapter pattern). Nothing after them knows source-specific field names.
- **`JobPosting`** is an immutable Pydantic model, the shared language of the
  application.
- **Storage** remembers what was seen and sent, so every run is idempotent.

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

### Schema migrations

The schema version lives in `PRAGMA user_version`. Migrations are appended to
`_MIGRATIONS` in `storage.py` and applied automatically on start-up; a
database from a newer version is refused.
