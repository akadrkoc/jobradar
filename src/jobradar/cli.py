"""Command-line interface for JobRadar.

Commands are added gradually as the underlying features are implemented.
"""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

import typer

from jobradar import __version__
from jobradar.config import (
    ConfigError,
    ScoringConfig,
    get_required_env,
    load_config,
    load_smtp_settings,
)
from jobradar.filters import Decision, FilterResult, JobFilter
from jobradar.models import JobLocation, JobPosting, JobSource, JobStatus
from jobradar.notifications.base import Digest, DigestJob, NotificationError
from jobradar.notifications.email import (
    build_message,
    render_html,
    render_text,
    send_message,
)
from jobradar.scoring import MAX_SCORE, score_job
from jobradar.sources.nav import (
    FeedSyncResult,
    NavApiError,
    NavClient,
    NavFeedItem,
    NavNormalizationError,
    fetch_public_token,
    latest_by_entry,
    to_job_posting,
)

OSLO_TZ = ZoneInfo("Europe/Oslo")
EMAIL_PREVIEW_PATH = Path("data/email-preview.html")

app = typer.Typer(
    name="jobradar",
    help="Find junior developer jobs in Norway from official job APIs.",
    no_args_is_help=True,
    add_completion=False,
)


def _version_callback(value: bool) -> None:
    """Print the installed version and exit when ``--version`` is given."""
    if value:
        typer.echo(f"jobradar {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            help="Show the version and exit.",
            callback=_version_callback,
            is_eager=True,
        ),
    ] = False,
) -> None:
    """JobRadar: a daily digest of relevant job postings."""


def make_nav_client(token: str) -> NavClient:
    """Create the NAV client. Kept separate so tests can replace it."""
    return NavClient(token)


@app.command()
def fetch(
    since_hours: Annotated[
        int,
        typer.Option(
            min=1, max=24 * 14, help="Read feed changes from this many hours ago."
        ),
    ] = 24,
    max_pages: Annotated[
        int, typer.Option(min=1, max=20, help="Maximum number of feed pages to read.")
    ] = 3,
    show: Annotated[
        int, typer.Option(min=0, help="Number of active ads to list.")
    ] = 10,
    details: Annotated[
        bool,
        typer.Option(
            "--details",
            help="Fetch full details for the listed ads (one request per ad).",
        ),
    ] = False,
    public_token: Annotated[
        bool,
        typer.Option(
            "--public-token",
            help="Use NAV's public token (development experiments only).",
        ),
    ] = False,
) -> None:
    """Read recent changes from the NAV feed and print a summary.

    Nothing is stored yet; storage arrives in a later phase.
    """
    try:
        token = fetch_public_token() if public_token else get_required_env("NAV_TOKEN")
        since = datetime.now(UTC) - timedelta(hours=since_hours)
        config = load_config() if details else None
        job_filter = JobFilter(config.filters) if config else None
        with make_nav_client(token) as nav:
            result = nav.sync(since=since, max_pages=max_pages)
            ads = latest_by_entry(result.items)
            active = [ad for ad in ads if ad.is_active]
            _print_summary(result, ads, active)
            for ad in active[:show]:
                if config is not None and job_filter is not None:
                    _print_details(nav, ad, job_filter, config.scoring)
                else:
                    location = ad.municipal.title() or "Unknown location"
                    typer.echo(f"- {ad.title} | {ad.business_name} | {location}")
    except (ConfigError, NavApiError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


def _print_summary(
    result: FeedSyncResult, ads: list[NavFeedItem], active: list[NavFeedItem]
) -> None:
    typer.echo(f"Pages fetched:  {result.pages_fetched}")
    typer.echo(f"Feed items:     {len(result.items)}")
    typer.echo(f"Unique ads:     {len(ads)}")
    typer.echo(f"Active ads:     {len(active)}")
    typer.echo(f"Inactive ads:   {len(ads) - len(active)}")
    if not result.reached_end:
        typer.echo("More changes are available (raise --max-pages to read them).")


def _print_details(
    nav: NavClient, ad: NavFeedItem, job_filter: JobFilter, scoring: ScoringConfig
) -> None:
    """Fetch one ad, convert it to a JobPosting, filter it and print a summary."""
    try:
        entry = nav.get_entry(ad.entry_id)
        job = to_job_posting(entry) if entry else None
    except NavNormalizationError as exc:
        typer.echo(f"- {ad.title}: skipped ({exc})")
        return
    if job is None:
        typer.echo(f"- {ad.title}: no longer available")
        return

    deadline = job.deadline.isoformat() if job.deadline else job.deadline_text
    typer.echo(f"- {job.title}")
    typer.echo(f"    Company:   {job.company or '-'}")
    typer.echo(f"    Location:  {job.location or '-'}")
    typer.echo(f"    Type:      {job.employment_type or '-'}")
    typer.echo(f"    Deadline:  {deadline or '-'}")
    typer.echo(f"    Apply:     {job.application_url or job.url}")

    result = job_filter.evaluate(job, today=datetime.now(OSLO_TZ).date())
    typer.echo(f"    Decision:  {result.decision.upper()} - {' '.join(result.reasons)}")
    if result.is_relevant:
        typer.echo(f"    Score:     {score_job(job, scoring)}/{MAX_SCORE}")
    if result.matched_keywords:
        typer.echo(f"    Keywords:  {', '.join(result.matched_keywords)}")
    for note in result.notes:
        typer.echo(f"    Note:      {note.label} ({note.requirement})")


@app.command("test-email")
def test_email(
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run", help="Print the email and save the HTML; send nothing."
        ),
    ] = False,
) -> None:
    """Send a sample digest with made-up jobs to check the email settings."""
    digest = sample_digest(datetime.now(OSLO_TZ).date())
    if dry_run:
        EMAIL_PREVIEW_PATH.parent.mkdir(parents=True, exist_ok=True)
        EMAIL_PREVIEW_PATH.write_text(render_html(digest), encoding="utf-8")
        typer.echo(render_text(digest))
        typer.echo(f"Dry run: nothing was sent. HTML saved to {EMAIL_PREVIEW_PATH}")
        return
    try:
        settings = load_smtp_settings()
        send_message(build_message(digest, settings), settings)
    except (ConfigError, NotificationError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo("Test email sent. Check your inbox (and the spam folder).")


def sample_digest(day: date) -> Digest:
    """Two fictional jobs that show every part of the email."""

    def job(number: int, title: str, city: str, **extra: date | str) -> JobPosting:
        return JobPosting(
            source=JobSource.NAV,
            external_id=f"sample-{number}",
            title=title,
            company="Eksempel Teknologi AS",
            locations=(JobLocation(city=city),),
            url=f"https://example.com/jobs/{number}",
            status=JobStatus.ACTIVE,
            **extra,
        )

    return Digest(
        day=day,
        jobs_processed=2,
        jobs=(
            DigestJob(
                job(
                    1,
                    "[Sample] Junior systemutvikler",
                    "OSLO",
                    deadline=day + timedelta(days=14),
                ),
                FilterResult(
                    Decision.MATCH, ("Junior signal: junior.",), ("junior", "java")
                ),
                score=56,
            ),
            DigestJob(
                job(2, "[Sample] Utvikler", "BÆRUM", deadline_text="Snarest"),
                FilterResult(
                    Decision.REVIEW, ("No junior or graduate signal.",), ("utvikler",)
                ),
                score=16,
                is_update=True,
            ),
        ),
    )
