"""Tests for SQLite storage and deduplication."""

import hashlib
import sqlite3
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from jobradar.models import JobLocation, JobPosting, JobSource, JobStatus
from jobradar.storage import (
    _MIGRATIONS,
    Storage,
    StorageError,
    UpsertResult,
    content_hash,
    normalize_url,
    url_hash,
)

T0 = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
T1 = T0 + timedelta(days=1)
T2 = T0 + timedelta(days=2)


def make_job(external_id: str = "job-1", **overrides: Any) -> JobPosting:
    data: dict[str, Any] = {
        "source": JobSource.NAV,
        "external_id": external_id,
        "title": "Junior utvikler",
        "company": "Fjordkode AS",
        "locations": (JobLocation(city="Fornebu", municipality="Bærum"),),
        "url": f"https://arbeidsplassen.nav.no/stillinger/stilling/{external_id}",
        "deadline": date(2027, 1, 15),
        "description": "Vi søker en nyutdannet utvikler.",
        "status": JobStatus.ACTIVE,
    }
    data.update(overrides)
    return JobPosting(**data)


@pytest.fixture
def db() -> Iterator[Storage]:
    with Storage(":memory:") as storage:
        yield storage


# --------------------------------------------------------------------------
# URL normalization and hashing
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.com/job", "https://example.com/job"),
        ("HTTPS://EXAMPLE.com/job", "https://example.com/job"),
        ("https://example.com/job/", "https://example.com/job"),
        ("https://example.com:443/job", "https://example.com/job"),
        ("http://example.com:80/job", "http://example.com/job"),
        ("https://example.com:8443/job", "https://example.com:8443/job"),
        ("https://example.com/job#apply", "https://example.com/job"),
        ("https://example.com/job?b=2&a=1", "https://example.com/job?a=1&b=2"),
        (
            "https://example.com/job?id=7&utm_source=nav&UTM_Medium=x&fbclid=abc",
            "https://example.com/job?id=7",
        ),
        ("  https://example.com/job  ", "https://example.com/job"),
    ],
)
def test_normalize_url(url: str, expected: str) -> None:
    assert normalize_url(url) == expected


def test_normalize_url_keeps_path_case() -> None:
    # Paths can be case-sensitive on the server, so they are left alone.
    assert normalize_url("https://example.com/Job/ABC") == "https://example.com/Job/ABC"


def test_url_hash_is_stable_sha256_of_normalized_url() -> None:
    expected = hashlib.sha256(b"https://example.com/job?id=7").hexdigest()

    assert url_hash("HTTPS://Example.com/job/?utm_source=nav&id=7#x") == expected
    assert len(expected) == 64


def test_url_hash_differs_for_different_jobs() -> None:
    assert url_hash("https://example.com/job/1") != url_hash(
        "https://example.com/job/2"
    )


def test_content_hash_ignores_timestamps_and_status() -> None:
    job = make_job()
    changed_meta = job.model_copy(
        update={
            "published_at": T0,
            "updated_at": T1,
            "status": JobStatus.INACTIVE,
        }
    )

    assert content_hash(job) == content_hash(changed_meta)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title", "Junior utvikler (Java)"),
        ("company", "Annet AS"),
        ("locations", (JobLocation(city="Oslo"),)),
        ("deadline", date(2027, 2, 1)),
        ("description", "Ny tekst."),
        ("application_url", "https://example.com/apply"),
    ],
)
def test_content_hash_changes_when_content_changes(field: str, value: object) -> None:
    job = make_job()

    assert content_hash(job) != content_hash(job.model_copy(update={field: value}))


# --------------------------------------------------------------------------
# Upsert: new, unchanged, updated, duplicate
# --------------------------------------------------------------------------


def test_new_job_is_inserted(db: Storage) -> None:
    assert db.upsert_job(make_job(), seen_at=T0) is UpsertResult.NEW

    stored = db.get_job("nav", "job-1")
    assert stored is not None
    assert stored.job == make_job()
    assert stored.first_seen_at == stored.last_seen_at == T0
    assert stored.content_changed_at == T0


def test_repeating_the_same_job_is_idempotent(db: Storage) -> None:
    db.upsert_job(make_job(), seen_at=T0)

    assert db.upsert_job(make_job(), seen_at=T1) is UpsertResult.UNCHANGED
    assert db.upsert_job(make_job(), seen_at=T1) is UpsertResult.UNCHANGED

    stored = db.get_job("nav", "job-1")
    assert stored is not None
    assert stored.first_seen_at == T0
    assert stored.last_seen_at == T1
    assert stored.content_changed_at == T0
    assert db.count_jobs() == {JobStatus.ACTIVE: 1, JobStatus.INACTIVE: 0}


def test_last_seen_never_moves_backwards(db: Storage) -> None:
    db.upsert_job(make_job(), seen_at=T2)
    db.upsert_job(make_job(), seen_at=T1)

    stored = db.get_job("nav", "job-1")
    assert stored is not None
    assert stored.last_seen_at == T2


def test_changed_content_is_an_update_not_a_duplicate(db: Storage) -> None:
    db.upsert_job(make_job(), seen_at=T0)
    changed = make_job(title="Junior utvikler – Java", deadline=date(2027, 2, 1))

    assert db.upsert_job(changed, seen_at=T1) is UpsertResult.UPDATED

    stored = db.get_job("nav", "job-1")
    assert stored is not None
    assert stored.job.title == "Junior utvikler – Java"
    assert stored.job.deadline == date(2027, 2, 1)
    assert stored.first_seen_at == T0
    assert stored.content_changed_at == T1


def test_status_change_is_an_update(db: Storage) -> None:
    db.upsert_job(make_job(), seen_at=T0)

    result = db.upsert_job(make_job(status=JobStatus.INACTIVE), seen_at=T1)

    assert result is UpsertResult.UPDATED
    stored = db.get_job("nav", "job-1")
    assert stored is not None
    assert stored.job.status is JobStatus.INACTIVE
    # Only the status changed, so the content timestamp stays the same.
    assert stored.content_changed_at == T0


def test_same_url_under_another_id_is_a_duplicate(db: Storage) -> None:
    db.upsert_job(make_job("job-1", url="https://example.com/job/1"), seen_at=T0)
    copy = make_job("job-2", url="https://EXAMPLE.com/job/1/?utm_source=nav")

    assert db.upsert_job(copy, seen_at=T1) is UpsertResult.DUPLICATE
    assert db.get_job("nav", "job-2") is None


def test_update_to_a_url_used_by_another_job_is_a_duplicate(db: Storage) -> None:
    db.upsert_job(make_job("job-1", url="https://example.com/job/1"), seen_at=T0)
    db.upsert_job(make_job("job-2", url="https://example.com/job/2"), seen_at=T0)

    moved = make_job("job-2", url="https://example.com/job/1", title="Ny tittel")

    assert db.upsert_job(moved, seen_at=T1) is UpsertResult.DUPLICATE
    stored = db.get_job("nav", "job-2")
    assert stored is not None
    assert stored.job.title == "Junior utvikler"  # nothing was written


def test_job_may_change_its_own_url(db: Storage) -> None:
    db.upsert_job(make_job(url="https://example.com/old"), seen_at=T0)

    result = db.upsert_job(make_job(url="https://example.com/new"), seen_at=T1)

    assert result is UpsertResult.UPDATED


def test_unknown_job_returns_none(db: Storage) -> None:
    assert db.get_job("nav", "missing") is None


# --------------------------------------------------------------------------
# Inactive and reactivated jobs
# --------------------------------------------------------------------------


def test_mark_inactive(db: Storage) -> None:
    db.upsert_job(make_job(), seen_at=T0)

    assert db.mark_inactive("nav", "job-1", seen_at=T1) is True
    assert db.mark_inactive("nav", "job-1", seen_at=T2) is False

    stored = db.get_job("nav", "job-1")
    assert stored is not None
    assert stored.job.status is JobStatus.INACTIVE
    assert db.count_jobs() == {JobStatus.ACTIVE: 0, JobStatus.INACTIVE: 1}


def test_mark_inactive_for_unknown_job_does_nothing(db: Storage) -> None:
    assert db.mark_inactive("nav", "never-seen", seen_at=T0) is False
    assert db.get_job("nav", "never-seen") is None


def test_inactive_jobs_are_not_pending(db: Storage) -> None:
    db.upsert_job(make_job(), seen_at=T0)
    db.mark_inactive("nav", "job-1", seen_at=T1)

    assert db.pending_notifications() == []


def test_reactivated_job_is_an_update(db: Storage) -> None:
    db.upsert_job(make_job(), seen_at=T0)
    db.mark_inactive("nav", "job-1", seen_at=T1)

    assert db.upsert_job(make_job(), seen_at=T2) is UpsertResult.UPDATED
    assert [s.job.external_id for s in db.pending_notifications()] == ["job-1"]


def test_closed_job_keeps_no_description(db: Storage) -> None:
    db.upsert_job(make_job(), seen_at=T0)
    db.upsert_job(make_job("job-2", status=JobStatus.INACTIVE), seen_at=T0)

    db.mark_inactive("nav", "job-1", seen_at=T1)

    for external_id in ("job-1", "job-2"):
        stored = db.get_job("nav", external_id)
        assert stored is not None
        assert stored.job.description == ""
        assert stored.job.title == "Junior utvikler"


def test_sent_job_that_opens_again_unchanged_is_not_sent_twice(db: Storage) -> None:
    db.upsert_job(make_job(), seen_at=T0)
    db.record_notifications(db.pending_notifications(), sent_at=T0)
    db.mark_inactive("nav", "job-1", seen_at=T1)

    db.upsert_job(make_job(), seen_at=T2)

    assert db.pending_notifications() == []
    stored = db.get_job("nav", "job-1")
    assert stored is not None
    assert stored.job.description == "Vi søker en nyutdannet utvikler."


# --------------------------------------------------------------------------
# Cleaning up old inactive jobs
# --------------------------------------------------------------------------


def _notification_count(db: Storage) -> int:
    return db._conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0]


def test_delete_removes_only_old_inactive_jobs(db: Storage) -> None:
    db.upsert_job(make_job("old-inactive"), seen_at=T0)
    db.mark_inactive("nav", "old-inactive", seen_at=T0)
    db.upsert_job(make_job("new-inactive"), seen_at=T0)
    db.mark_inactive("nav", "new-inactive", seen_at=T2)
    db.upsert_job(make_job("old-active"), seen_at=T0)

    deleted = db.delete_inactive_older_than(T1)

    assert deleted == 1
    assert db.get_job("nav", "old-inactive") is None
    assert db.get_job("nav", "new-inactive") is not None
    assert db.get_job("nav", "old-active") is not None  # active: never deleted


def test_delete_keeps_job_last_seen_exactly_at_cutoff(db: Storage) -> None:
    db.upsert_job(make_job(), seen_at=T0)
    db.mark_inactive("nav", "job-1", seen_at=T1)

    assert db.delete_inactive_older_than(T1) == 0


def test_delete_also_removes_notifications(db: Storage) -> None:
    db.upsert_job(make_job("gone"), seen_at=T0)
    db.upsert_job(make_job("kept"), seen_at=T0)
    db.record_notifications(db.pending_notifications(), sent_at=T0)
    db.mark_inactive("nav", "gone", seen_at=T0)

    db.delete_inactive_older_than(T1)

    assert _notification_count(db) == 1


def test_delete_returns_zero_when_nothing_matches(db: Storage) -> None:
    assert db.delete_inactive_older_than(T2) == 0


def test_delete_rejects_naive_cutoff(db: Storage) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        db.delete_inactive_older_than(datetime(2026, 12, 20))


def test_deleted_job_seen_again_is_new(db: Storage) -> None:
    db.upsert_job(make_job(), seen_at=T0)
    db.mark_inactive("nav", "job-1", seen_at=T0)
    db.delete_inactive_older_than(T1)

    assert db.upsert_job(make_job(), seen_at=T2) is UpsertResult.NEW


# --------------------------------------------------------------------------
# Notifications
# --------------------------------------------------------------------------


def test_new_active_jobs_are_pending_oldest_first(db: Storage) -> None:
    db.upsert_job(make_job("job-2"), seen_at=T1)
    db.upsert_job(make_job("job-1"), seen_at=T0)

    pending = db.pending_notifications()

    assert [s.job.external_id for s in pending] == ["job-1", "job-2"]
    assert not any(s.previously_notified for s in pending)


def test_sent_jobs_are_not_sent_again(db: Storage) -> None:
    db.upsert_job(make_job(), seen_at=T0)
    db.record_notifications(db.pending_notifications(), sent_at=T0)

    db.upsert_job(make_job(), seen_at=T1)  # seen again, unchanged

    assert db.pending_notifications() == []


def test_failed_delivery_keeps_job_pending(db: Storage) -> None:
    db.upsert_job(make_job(), seen_at=T0)
    pending = db.pending_notifications()

    # Delivery failed, so record_notifications() is never called.

    assert db.pending_notifications() == pending


def test_recording_twice_is_harmless(db: Storage) -> None:
    db.upsert_job(make_job(), seen_at=T0)
    pending = db.pending_notifications()

    db.record_notifications(pending, sent_at=T0)
    db.record_notifications(pending, sent_at=T1)

    assert db.pending_notifications() == []


def test_updated_job_is_pending_again_and_marked_as_update(db: Storage) -> None:
    db.upsert_job(make_job(), seen_at=T0)
    db.record_notifications(db.pending_notifications(), sent_at=T0)

    db.upsert_job(make_job(deadline=date(2027, 3, 1)), seen_at=T1)

    pending = db.pending_notifications()
    assert len(pending) == 1
    assert pending[0].previously_notified is True
    assert pending[0].job.deadline == date(2027, 3, 1)


def test_recorded_hash_is_the_version_that_was_sent(db: Storage) -> None:
    db.upsert_job(make_job(), seen_at=T0)
    sent_version = db.pending_notifications()

    # The job changes while the email is being sent...
    db.upsert_job(make_job(title="Endret tittel"), seen_at=T1)
    db.record_notifications(sent_version, sent_at=T1)

    # ...so the new version is still pending.
    pending = db.pending_notifications()
    assert [s.job.title for s in pending] == ["Endret tittel"]


def test_channels_are_tracked_separately(db: Storage) -> None:
    db.upsert_job(make_job(), seen_at=T0)
    db.record_notifications(db.pending_notifications(), sent_at=T0, channel="email")

    assert db.pending_notifications(channel="email") == []
    assert len(db.pending_notifications(channel="slack")) == 1


# --------------------------------------------------------------------------
# Sync state
# --------------------------------------------------------------------------


def test_sync_state_round_trip(db: Storage) -> None:
    assert db.load_sync_state("nav") is None

    db.save_sync_state(
        "nav", {"page_url": "/api/v1/feed/a", "etag": None}, updated_at=T0
    )
    db.save_sync_state(
        "nav", {"page_url": "/api/v1/feed/b", "etag": "e"}, updated_at=T1
    )

    assert db.load_sync_state("nav") == {"page_url": "/api/v1/feed/b", "etag": "e"}


# --------------------------------------------------------------------------
# Transactions
# --------------------------------------------------------------------------


def test_transaction_rolls_back_everything_on_error(db: Storage) -> None:
    with pytest.raises(RuntimeError), db.transaction():
        db.upsert_job(make_job("job-1"), seen_at=T0)
        db.save_sync_state("nav", {"page_url": "/x"}, updated_at=T0)
        raise RuntimeError("crash in the middle of a run")

    assert db.get_job("nav", "job-1") is None
    assert db.load_sync_state("nav") is None


def test_transaction_commits_all_writes_together(db: Storage) -> None:
    with db.transaction():
        db.upsert_job(make_job("job-1"), seen_at=T0)
        db.upsert_job(make_job("job-2"), seen_at=T0)
        db.save_sync_state("nav", {"page_url": "/x"}, updated_at=T0)

    assert db.count_jobs()[JobStatus.ACTIVE] == 2
    assert db.load_sync_state("nav") == {"page_url": "/x"}


def test_nested_transaction_error_rolls_back_outer_work(db: Storage) -> None:
    with pytest.raises(ValueError), db.transaction():
        db.upsert_job(make_job("job-1"), seen_at=T0)
        with db.transaction():
            raise ValueError("inner failure")

    assert db.get_job("nav", "job-1") is None


def test_storage_is_usable_after_a_rollback(db: Storage) -> None:
    with pytest.raises(RuntimeError), db.transaction():
        raise RuntimeError

    assert db.upsert_job(make_job(), seen_at=T0) is UpsertResult.NEW


# --------------------------------------------------------------------------
# Safety and robustness
# --------------------------------------------------------------------------


def test_sql_injection_in_job_data_is_stored_as_plain_text(db: Storage) -> None:
    evil = "x'); DROP TABLE jobs; --"
    db.upsert_job(make_job(evil, title=evil, company=evil), seen_at=T0)

    stored = db.get_job("nav", evil)
    assert stored is not None
    assert stored.job.title == evil
    assert db.count_jobs()[JobStatus.ACTIVE] == 1


def test_norwegian_characters_round_trip(db: Storage) -> None:
    job = make_job(
        title="Utvikler – Ærlig, Østlandet og Ålesund",
        locations=(JobLocation(city="Lillestrøm", county="Akershus"),),
    )
    db.upsert_job(job, seen_at=T0)

    stored = db.get_job("nav", "job-1")
    assert stored is not None
    assert stored.job == job


def test_naive_datetime_is_rejected(db: Storage) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        db.upsert_job(make_job(), seen_at=datetime(2026, 12, 20, 8, 0))


# --------------------------------------------------------------------------
# Files and schema
# --------------------------------------------------------------------------


def test_data_survives_reopening_the_file(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "jobradar.db"

    with Storage(path) as first:
        first.upsert_job(make_job(), seen_at=T0)

    with Storage(path) as second:
        assert second.schema_version == 2
        assert second.upsert_job(make_job(), seen_at=T1) is UpsertResult.UNCHANGED


def test_upgrade_erases_descriptions_of_closed_jobs(tmp_path: Path) -> None:
    path = tmp_path / "v1.db"
    conn = sqlite3.connect(path)
    conn.executescript(_MIGRATIONS[0] + "PRAGMA user_version = 1;")
    for external_id, status in (("open", "active"), ("closed", "inactive")):
        conn.execute(
            "INSERT INTO jobs (source, external_id, url_hash, content_hash, status, "
            "data, first_seen_at, last_seen_at, content_changed_at) "
            "VALUES ('nav', ?, ?, 'hash', ?, ?, ?, ?, ?)",
            (
                external_id,
                external_id,
                status,
                make_job(external_id).model_dump_json(),
                *[T0.isoformat()] * 3,
            ),
        )
    conn.commit()
    conn.close()

    with Storage(path) as db:
        jobs = [db.get_job("nav", external_id) for external_id in ("open", "closed")]
    descriptions = {s.job.external_id: s.job.description for s in jobs if s}

    assert descriptions == {"open": "Vi søker en nyutdannet utvikler.", "closed": ""}


def test_database_from_a_newer_version_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "future.db"
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA user_version = 99")
    conn.close()

    with pytest.raises(StorageError, match="newer"):
        Storage(path)


def test_unique_constraint_protects_identity(db: Storage) -> None:
    db.upsert_job(make_job(), seen_at=T0)

    # Bypass upsert_job to prove the database itself enforces uniqueness.
    with pytest.raises(sqlite3.IntegrityError):
        db._conn.execute(
            "INSERT INTO jobs (source, external_id, url_hash, content_hash, status, "
            "data, first_seen_at, last_seen_at, content_changed_at) "
            "VALUES ('nav', 'job-1', 'other', 'h', 'active', '{}', 't', 't', 't')"
        )
