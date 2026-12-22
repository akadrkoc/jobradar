"""SQLite storage: job history, deduplication, notifications and sync state.

Design rules:

- Every SQL statement uses ``?`` placeholders, never string formatting, so
  data from job ads can never change the meaning of a query.
- A job's identity is ``(source, external_id)``. Its content is summarised in
  a SHA-256 ``content_hash``; a different hash means the ad was *updated*.
- A notification row stores the content hash that was sent. A job is pending
  again only if its content changed afterwards, so an unchanged job is never
  sent twice, while an updated one is not silently ignored.
- A closed (inactive) job keeps only what is needed to recognise it again:
  its description, the free text where contact people can appear, is erased
  at once. NAV's terms require closed ads to be removed straight away and
  personal data to be kept no longer than needed.
- Write methods run inside a transaction. Callers can group several writes
  (e.g. all jobs of a run plus the new sync cursor) with :meth:`transaction`,
  so a crash never leaves half of a run saved.
"""

import hashlib
import json
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from types import TracebackType
from typing import Any, Self
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from jobradar.models import JobPosting, JobStatus

DEFAULT_DB_PATH = Path("data/jobradar.db")
EMAIL_CHANNEL = "email"

# Query parameters that only track where a click came from.
_TRACKING_PARAMS = frozenset({"fbclid", "gclid", "mc_cid", "mc_eid"})
_TRACKING_PREFIXES = ("utm_",)

# Fields that make up a job's content. Timestamps are left out on purpose:
# a new "updated" time without any visible change is not a real update.
_CONTENT_FIELDS = frozenset(
    {
        "title",
        "company",
        "locations",
        "url",
        "application_url",
        "deadline",
        "deadline_text",
        "description",
        "employment_type",
    }
)

# Schema migrations. Index i upgrades the database from version i to i + 1.
# Never edit a migration that has been released; append a new one instead.
_MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE jobs (
        id                 INTEGER PRIMARY KEY,
        source             TEXT NOT NULL,
        external_id        TEXT NOT NULL,
        url_hash           TEXT NOT NULL UNIQUE,
        content_hash       TEXT NOT NULL,
        status             TEXT NOT NULL CHECK (status IN ('active', 'inactive')),
        data               TEXT NOT NULL,
        first_seen_at      TEXT NOT NULL,
        last_seen_at       TEXT NOT NULL,
        content_changed_at TEXT NOT NULL,
        UNIQUE (source, external_id)
    );

    CREATE INDEX jobs_status ON jobs (status);

    CREATE TABLE notifications (
        id           INTEGER PRIMARY KEY,
        job_id       INTEGER NOT NULL REFERENCES jobs (id) ON DELETE CASCADE,
        content_hash TEXT NOT NULL,
        channel      TEXT NOT NULL,
        sent_at      TEXT NOT NULL,
        UNIQUE (job_id, content_hash, channel)
    );

    CREATE TABLE sync_state (
        source     TEXT PRIMARY KEY,
        state      TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    """,
    # 2: closed jobs no longer keep their description.
    """
    UPDATE jobs SET data = json_set(data, '$.description', '')
    WHERE status = 'inactive';
    """,
)


class StorageError(Exception):
    """The database cannot be used, e.g. it was created by a newer version."""


class UpsertResult(StrEnum):
    """What :meth:`Storage.upsert_job` did with a posting."""

    NEW = "new"
    UPDATED = "updated"
    UNCHANGED = "unchanged"
    DUPLICATE = "duplicate"


@dataclass(frozen=True, slots=True)
class StoredJob:
    """A job posting together with its database bookkeeping."""

    id: int
    job: JobPosting
    content_hash: str
    first_seen_at: datetime
    last_seen_at: datetime
    content_changed_at: datetime
    previously_notified: bool = False


# --------------------------------------------------------------------------
# Hashing
# --------------------------------------------------------------------------


def normalize_url(url: str) -> str:
    """Return a canonical form of ``url`` so equal links get equal hashes.

    Lower-cases scheme and host, removes default ports, fragments, trailing
    slashes and tracking parameters (``utm_*``, ``fbclid``...), and sorts the
    remaining query parameters. The stored URL itself is never changed.

    >>> normalize_url("HTTPS://Example.com:443/Job/?b=2&utm_source=nav&a=1#top")
    'https://example.com/Job?a=1&b=2'
    """
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    port = parts.port
    if port is not None and (scheme, port) not in (("http", 80), ("https", 443)):
        host = f"{host}:{port}"

    path = parts.path.rstrip("/")
    query = urlencode(
        sorted(
            (key, value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if key.lower() not in _TRACKING_PARAMS
            and not key.lower().startswith(_TRACKING_PREFIXES)
        )
    )
    return urlunsplit((scheme, host, path, query, ""))


def url_hash(url: str) -> str:
    """SHA-256 hex digest of the normalized URL."""
    return hashlib.sha256(normalize_url(url).encode("utf-8")).hexdigest()


def content_hash(job: JobPosting) -> str:
    """SHA-256 hex digest of the fields that matter to a reader of the ad."""
    content = job.model_dump(mode="json", include=set(_CONTENT_FIELDS))
    canonical = json.dumps(content, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------


class Storage:
    """Thin layer over one SQLite database file.

    Use it as a context manager so the connection is always closed::

        with Storage(Path("data/jobradar.db")) as db:
            with db.transaction():
                result = db.upsert_job(job, seen_at=now)

    Pass ``":memory:"`` as the path for a throw-away database (used in tests).
    """

    def __init__(self, path: Path | str = DEFAULT_DB_PATH) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None: we start and end transactions ourselves, so it
        # is always explicit when data is committed.
        self._conn = sqlite3.connect(path, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._transaction_depth = 0
        try:
            self._migrate()
        except Exception:
            self._conn.close()
            raise

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the database connection."""
        self._conn.close()

    @property
    def schema_version(self) -> int:
        """Current schema version stored in the database file."""
        return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Run the block in one transaction: all of it is saved, or none.

        Nested calls join the outer transaction, so methods that use a
        transaction internally can safely be grouped by the caller.
        """
        if self._transaction_depth > 0:
            self._transaction_depth += 1
            try:
                yield
            finally:
                self._transaction_depth -= 1
            return

        self._conn.execute("BEGIN IMMEDIATE")
        self._transaction_depth = 1
        try:
            yield
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        else:
            self._conn.execute("COMMIT")
        finally:
            self._transaction_depth = 0

    # ---- jobs -------------------------------------------------------------

    def upsert_job(self, job: JobPosting, *, seen_at: datetime) -> UpsertResult:
        """Insert a new job or update a known one. Safe to repeat (idempotent).

        Returns:
            ``NEW`` for an unknown job, ``UPDATED`` if its content or status
            changed, ``UNCHANGED`` if only ``last_seen_at`` moved, and
            ``DUPLICATE`` if another job already uses the same URL (nothing is
            written in that case).
        """
        seen = _to_db_time(seen_at)
        new_url_hash = url_hash(job.url)
        new_content_hash = content_hash(job)
        data = _data_to_store(job)

        with self.transaction():
            row = self._conn.execute(
                "SELECT id, url_hash, content_hash, status FROM jobs "
                "WHERE source = ? AND external_id = ?",
                (job.source.value, job.external_id),
            ).fetchone()

            if row is None:
                if self._url_taken(new_url_hash, exclude_id=None):
                    return UpsertResult.DUPLICATE
                self._conn.execute(
                    "INSERT INTO jobs (source, external_id, url_hash, content_hash, "
                    "status, data, first_seen_at, last_seen_at, content_changed_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        job.source.value,
                        job.external_id,
                        new_url_hash,
                        new_content_hash,
                        job.status.value,
                        data,
                        seen,
                        seen,
                        seen,
                    ),
                )
                return UpsertResult.NEW

            if (
                row["content_hash"] == new_content_hash
                and row["status"] == job.status.value
            ):
                self._touch(row["id"], seen)
                return UpsertResult.UNCHANGED

            if row["url_hash"] != new_url_hash and self._url_taken(
                new_url_hash, exclude_id=row["id"]
            ):
                return UpsertResult.DUPLICATE

            content_changed = row["content_hash"] != new_content_hash
            self._conn.execute(
                "UPDATE jobs SET url_hash = ?, content_hash = ?, status = ?, data = ?, "
                "last_seen_at = MAX(last_seen_at, ?), "
                "content_changed_at = CASE WHEN ? THEN ? ELSE content_changed_at END "
                "WHERE id = ?",
                (
                    new_url_hash,
                    new_content_hash,
                    job.status.value,
                    data,
                    seen,
                    content_changed,
                    seen,
                    row["id"],
                ),
            )
            return UpsertResult.UPDATED

    def mark_inactive(
        self, source: str, external_id: str, *, seen_at: datetime
    ) -> bool:
        """Mark a known job as inactive (e.g. NAV reported it as INACTIVE).

        The description is erased; the hashes stay, so an unchanged job that
        opens again is still recognised as already sent.

        Returns:
            ``True`` if an active job was changed, ``False`` if the job is
            unknown or already inactive.
        """
        with self.transaction():
            cursor = self._conn.execute(
                "UPDATE jobs SET status = ?, last_seen_at = MAX(last_seen_at, ?), "
                "data = json_set(data, '$.description', '') "
                "WHERE source = ? AND external_id = ? AND status = ?",
                (
                    JobStatus.INACTIVE.value,
                    _to_db_time(seen_at),
                    source,
                    external_id,
                    JobStatus.ACTIVE.value,
                ),
            )
        return cursor.rowcount > 0

    def delete_inactive_older_than(self, cutoff: datetime) -> int:
        """Delete inactive jobs last seen before ``cutoff``.

        Keeps the database small and avoids holding data about closed ads
        longer than needed. Their notification rows are removed too, by the
        ``ON DELETE CASCADE`` foreign key (``PRAGMA foreign_keys`` is on).
        Active jobs are never deleted, however old.

        Returns:
            The number of deleted jobs.
        """
        with self.transaction():
            cursor = self._conn.execute(
                "DELETE FROM jobs WHERE status = ? AND last_seen_at < ?",
                (JobStatus.INACTIVE.value, _to_db_time(cutoff)),
            )
        return cursor.rowcount

    def get_job(self, source: str, external_id: str) -> StoredJob | None:
        """Return one stored job, or ``None`` if it is unknown."""
        row = self._conn.execute(
            "SELECT * FROM jobs WHERE source = ? AND external_id = ?",
            (source, external_id),
        ).fetchone()
        return None if row is None else _to_stored_job(row)

    def active_jobs(self) -> list[StoredJob]:
        """All stored jobs that are still open, oldest first."""
        rows = self._conn.execute(
            "SELECT * FROM jobs WHERE status = ? ORDER BY first_seen_at, id",
            (JobStatus.ACTIVE.value,),
        ).fetchall()
        return [_to_stored_job(row) for row in rows]

    def count_jobs(self) -> dict[JobStatus, int]:
        """Number of stored jobs per status."""
        counts = dict.fromkeys(JobStatus, 0)
        for row in self._conn.execute(
            "SELECT status, COUNT(*) AS n FROM jobs GROUP BY status"
        ):
            counts[JobStatus(row["status"])] = row["n"]
        return counts

    # ---- notifications ----------------------------------------------------

    def pending_notifications(self, channel: str = EMAIL_CHANNEL) -> list[StoredJob]:
        """Active jobs whose current content has not been sent on ``channel``.

        ``StoredJob.previously_notified`` is ``True`` when an older version of
        the job was already sent, i.e. the job is an update.
        """
        rows = self._conn.execute(
            """
            SELECT j.*,
                   EXISTS (SELECT 1 FROM notifications n
                           WHERE n.job_id = j.id AND n.channel = ?)
                       AS previously_notified
            FROM jobs j
            WHERE j.status = ?
              AND NOT EXISTS (SELECT 1 FROM notifications n
                              WHERE n.job_id = j.id
                                AND n.content_hash = j.content_hash
                                AND n.channel = ?)
            ORDER BY j.first_seen_at, j.id
            """,
            (channel, JobStatus.ACTIVE.value, channel),
        ).fetchall()
        return [_to_stored_job(row) for row in rows]

    def record_notifications(
        self,
        jobs: Iterable[StoredJob],
        *,
        sent_at: datetime,
        channel: str = EMAIL_CHANNEL,
    ) -> None:
        """Remember that ``jobs`` were sent. Call only after delivery succeeded.

        The content hash stored is the one in each ``StoredJob`` (the version
        that was actually sent), not whatever is in the database now.
        Recording the same job twice is harmless.
        """
        sent = _to_db_time(sent_at)
        with self.transaction():
            self._conn.executemany(
                "INSERT OR IGNORE INTO notifications "
                "(job_id, content_hash, channel, sent_at) VALUES (?, ?, ?, ?)",
                [(stored.id, stored.content_hash, channel, sent) for stored in jobs],
            )

    def last_notification_at(self) -> datetime | None:
        """When a job was last sent, or ``None`` if none ever was."""
        value = self._conn.execute("SELECT MAX(sent_at) FROM notifications").fetchone()
        return None if value[0] is None else _from_db_time(value[0])

    # ---- sync state -------------------------------------------------------

    def last_sync_at(self, source: str) -> datetime | None:
        """When ``source`` was last synchronized, or ``None`` if never."""
        row = self._conn.execute(
            "SELECT updated_at FROM sync_state WHERE source = ?", (source,)
        ).fetchone()
        return None if row is None else _from_db_time(row["updated_at"])

    def load_sync_state(self, source: str) -> dict[str, Any] | None:
        """Return the saved sync state for ``source`` (e.g. a NAV feed cursor)."""
        row = self._conn.execute(
            "SELECT state FROM sync_state WHERE source = ?", (source,)
        ).fetchone()
        return None if row is None else json.loads(row["state"])

    def save_sync_state(
        self, source: str, state: Mapping[str, Any], *, updated_at: datetime
    ) -> None:
        """Save (or replace) the sync state for ``source`` as JSON."""
        with self.transaction():
            self._conn.execute(
                "INSERT INTO sync_state (source, state, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT (source) DO UPDATE SET "
                "state = excluded.state, updated_at = excluded.updated_at",
                (source, json.dumps(dict(state)), _to_db_time(updated_at)),
            )

    # ---- internals --------------------------------------------------------

    def _url_taken(self, hash_value: str, *, exclude_id: int | None) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM jobs WHERE url_hash = ? AND id IS NOT ?",
            (hash_value, exclude_id),
        ).fetchone()
        return row is not None

    def _touch(self, job_id: int, seen: str) -> None:
        self._conn.execute(
            "UPDATE jobs SET last_seen_at = MAX(last_seen_at, ?) WHERE id = ?",
            (seen, job_id),
        )

    def _migrate(self) -> None:
        version = self.schema_version
        if version > len(_MIGRATIONS):
            raise StorageError(
                f"Database schema version {version} is newer than this program "
                f"supports ({len(_MIGRATIONS)}). Upgrade JobRadar."
            )
        for number, script in enumerate(_MIGRATIONS[version:], start=version + 1):
            # executescript runs the whole migration and the version bump in
            # one transaction, so a failed migration leaves nothing behind.
            # PRAGMA values cannot be bound with '?'; ``number`` is an int we
            # computed ourselves, never outside input.
            self._conn.executescript(
                f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;"
            )


def _data_to_store(job: JobPosting) -> str:
    """The JSON to save for ``job``: a closed job loses its description."""
    if not job.is_active:
        job = job.model_copy(update={"description": ""})
    return job.model_dump_json()


def _to_db_time(moment: datetime) -> str:
    """Store times as ISO 8601 in UTC so text comparison equals time order."""
    if moment.tzinfo is None:
        raise ValueError("Datetime must be timezone-aware.")
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def _from_db_time(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _to_stored_job(row: sqlite3.Row) -> StoredJob:
    keys = row.keys()
    return StoredJob(
        id=row["id"],
        # The status column is the single source of truth for the status;
        # mark_inactive() only updates the column, not the JSON copy.
        job=JobPosting.model_validate_json(row["data"]).model_copy(
            update={"status": JobStatus(row["status"])}
        ),
        content_hash=row["content_hash"],
        first_seen_at=_from_db_time(row["first_seen_at"]),
        last_seen_at=_from_db_time(row["last_seen_at"]),
        content_changed_at=_from_db_time(row["content_changed_at"]),
        previously_notified=bool(row["previously_notified"])
        if "previously_notified" in keys
        else False,
    )
