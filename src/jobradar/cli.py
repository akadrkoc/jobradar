"""Command-line interface for JobRadar.

Commands are added gradually as the underlying features are implemented.
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated

import typer

from jobradar import __version__
from jobradar.config import ConfigError, get_required_env
from jobradar.sources.nav import (
    NavApiError,
    NavClient,
    fetch_public_token,
    latest_by_entry,
)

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
        with make_nav_client(token) as nav:
            result = nav.sync(since=since, max_pages=max_pages)
    except (ConfigError, NavApiError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    ads = latest_by_entry(result.items)
    active = [ad for ad in ads if ad.is_active]

    typer.echo(f"Pages fetched:  {result.pages_fetched}")
    typer.echo(f"Feed items:     {len(result.items)}")
    typer.echo(f"Unique ads:     {len(ads)}")
    typer.echo(f"Active ads:     {len(active)}")
    typer.echo(f"Inactive ads:   {len(ads) - len(active)}")
    if not result.reached_end:
        typer.echo("More changes are available (raise --max-pages to read them).")

    for ad in active[:show]:
        location = ad.municipal.title() or "Unknown location"
        typer.echo(f"- {ad.title} | {ad.business_name} | {location}")
