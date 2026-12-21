"""Command-line interface for JobRadar.

Commands are added gradually as the underlying features are implemented.
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

import typer

from jobradar import __version__
from jobradar.config import (
    ConfigError,
    ScoringConfig,
    get_required_env,
    load_config,
)
from jobradar.filters import JobFilter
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
