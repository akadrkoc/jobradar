"""Command-line interface for JobRadar.

Commands are added gradually as the underlying features are implemented.
"""

from typing import Annotated

import typer

from jobradar import __version__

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
