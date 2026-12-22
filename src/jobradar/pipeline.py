"""One complete run: fetch changes, store relevant jobs, send the digest.

The order of the steps is what makes a run safe to repeat:

1. All network reads happen first. If NAV fails, nothing is written.
2. Jobs and the new feed position are saved in ONE transaction. A crash
   leaves the old position, so the next run simply reads the changes again.
3. The digest is built from the freshly synced database, so jobs that were
   closed since the last run are never sent.
4. Jobs are marked as sent only after the email was delivered.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import structlog

from jobradar.config import AppConfig, ScoringConfig
from jobradar.filters import JobFilter
from jobradar.models import JobPosting, JobSource
from jobradar.notifications.base import Digest, DigestJob
from jobradar.scoring import score_job
from jobradar.sources.nav import (
    FeedCursor,
    NavClient,
    NavFeedItem,
    NavResponseError,
    latest_by_entry,
    to_job_posting,
)
from jobradar.storage import Storage, StoredJob, UpsertResult

FIRST_SYNC_PERIOD = timedelta(hours=24)
KEEP_INACTIVE_FOR = timedelta(days=90)
PROGRESS_EVERY = 250

log = structlog.get_logger()

DigestSender = Callable[[Digest], None]


@dataclass(frozen=True, slots=True)
class SyncSummary:
    """What one synchronization with NAV did."""

    feed_items: int = 0
    ads_processed: int = 0
    new: int = 0
    updated: int = 0
    deactivated: int = 0
    skipped: int = 0


@dataclass(frozen=True, slots=True)
class RunResult:
    """Outcome of :func:`run`."""

    sync: SyncSummary
    digest: Digest
    sent: bool


def run(
    nav: NavClient,
    storage: Storage,
    config: AppConfig,
    *,
    now: datetime,
    today: date,
    send: DigestSender | None,
    first_sync_period: timedelta = FIRST_SYNC_PERIOD,
) -> RunResult:
    """Synchronize with NAV and send a digest of the jobs not sent before.

    Args:
        now: Current time (timezone-aware), passed in to keep runs testable.
        today: Current date in Norway, used for deadlines.
        send: Delivers the digest and raises if that fails. ``None`` means a
            dry run: jobs are stored, but nothing is sent or marked as sent.
        first_sync_period: How far back to look when the database is empty.

    An empty digest is not sent.
    """
    job_filter = JobFilter(config.filters)
    summary = sync_nav(
        nav,
        storage,
        job_filter,
        now=now,
        today=today,
        first_sync_period=first_sync_period,
    )
    digest, stored = build_digest(
        storage,
        job_filter,
        config.scoring,
        today=today,
        jobs_processed=summary.ads_processed,
    )
    if send is None or not digest.jobs:
        return RunResult(summary, digest, sent=False)

    send(digest)
    storage.record_notifications(stored, sent_at=now)
    log.info("digest_sent", jobs=len(digest.jobs))
    return RunResult(summary, digest, sent=True)


def sync_nav(
    nav: NavClient,
    storage: Storage,
    job_filter: JobFilter,
    *,
    now: datetime,
    today: date,
    first_sync_period: timedelta = FIRST_SYNC_PERIOD,
) -> SyncSummary:
    """Bring the database up to date with the NAV feed.

    Only relevant jobs are stored, plus changes to jobs already stored.
    Raises ``NavApiError`` without writing anything if NAV cannot be read; a
    single malformed ad is skipped and counted instead.
    """
    items, state = _read_feed(nav, storage, since=now - first_sync_period)
    ads = latest_by_entry(items)
    log.info("feed_read", items=len(items), ads=len(ads))

    jobs: list[JobPosting] = []
    closed: list[str] = []
    skipped = 0
    to_fetch = sum(ad.is_active for ad in ads)
    if to_fetch:
        log.info("fetching_details", ads=to_fetch, note="about 20 ads per second")
    fetched = 0
    for ad in ads:
        if not ad.is_active:
            closed.append(ad.entry_id)
            continue
        fetched += 1
        if fetched % PROGRESS_EVERY == 0:
            log.info("progress", fetched=fetched, of=to_fetch)
        try:
            entry = nav.get_entry(ad.entry_id)
            job = to_job_posting(entry) if entry else None
        except NavResponseError as exc:
            log.warning("ad_skipped", entry_id=ad.entry_id, reason=str(exc))
            skipped += 1
            continue
        if job is None or not job.is_active:  # closed after the feed was read
            closed.append(ad.entry_id)
        else:
            jobs.append(job)

    counts = dict.fromkeys(UpsertResult, 0)
    deactivated = 0
    with storage.transaction():
        for job in jobs:
            relevant = job_filter.evaluate(job, today=today).is_relevant
            if relevant or storage.get_job(job.source, job.external_id):
                counts[storage.upsert_job(job, seen_at=now)] += 1
        for entry_id in closed:
            deactivated += storage.mark_inactive(JobSource.NAV, entry_id, seen_at=now)
        storage.delete_inactive_older_than(now - KEEP_INACTIVE_FOR)
        storage.save_sync_state(JobSource.NAV, state, updated_at=now)

    summary = SyncSummary(
        feed_items=len(items),
        ads_processed=len(ads),
        new=counts[UpsertResult.NEW],
        updated=counts[UpsertResult.UPDATED],
        deactivated=deactivated,
        skipped=skipped,
    )
    log.info("sync_saved", new=summary.new, updated=summary.updated, skipped=skipped)
    return summary


def build_digest(
    storage: Storage,
    job_filter: JobFilter,
    scoring: ScoringConfig,
    *,
    today: date,
    jobs_processed: int,
) -> tuple[Digest, list[StoredJob]]:
    """Collect the relevant jobs that were not sent before.

    Jobs are filtered again here, because time passes (deadlines) and the
    user may have changed the configuration since they were stored.

    Returns:
        The digest and the stored jobs in it, to be recorded after delivery.
    """
    items: list[DigestJob] = []
    included: list[StoredJob] = []
    for stored in storage.pending_notifications():
        result = job_filter.evaluate(stored.job, today=today)
        if result.is_relevant:
            score = score_job(stored.job, scoring)
            items.append(
                DigestJob(stored.job, result, score, stored.previously_notified)
            )
            included.append(stored)
    return Digest(today, jobs_processed, tuple(items)), included


def _read_feed(
    nav: NavClient, storage: Storage, *, since: datetime
) -> tuple[list[NavFeedItem], dict[str, str | None]]:
    """Read everything new in the feed and the position to save afterwards."""
    state = storage.load_sync_state(JobSource.NAV)
    if state is None:
        result = nav.sync(since=since)
    else:
        result = nav.sync(FeedCursor(state["page_url"], state["etag"]))
    items = list(result.items)
    while not result.reached_end:
        result = nav.sync(result.cursor)
        items += result.items

    newest = state["newest_item_at"] if state else None
    if newest is not None:
        # The last page grows, so it is read again from the top. The feed is
        # in time order: older items were handled by an earlier run. Items
        # with the same time are kept, since a batch can share a timestamp.
        items = [i for i in items if i.modified_at >= datetime.fromisoformat(newest)]
    if items:
        newest = max(item.modified_at for item in items).isoformat()
    cursor = result.cursor
    return items, {
        "page_url": cursor.page_url,
        "etag": cursor.etag,
        "newest_item_at": newest,
    }
