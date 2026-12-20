"""Offline tests for the command-line interface."""

import subprocess
import sys

from typer.testing import CliRunner

from jobradar import __version__
from jobradar.cli import app

runner = CliRunner()


def test_help_shows_description() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "junior developer jobs" in result.output


def test_version_long_flag_prints_version() -> None:
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.output.strip() == f"jobradar {__version__}"


def test_version_short_flag_prints_version() -> None:
    result = runner.invoke(app, ["-V"])

    assert result.exit_code == 0
    assert __version__ in result.output


def test_no_arguments_shows_help() -> None:
    result = runner.invoke(app, [])

    # Click exits with code 2 when it prints help because no command was given.
    assert result.exit_code == 2
    assert "Usage" in result.output


def test_unknown_option_fails() -> None:
    result = runner.invoke(app, ["--does-not-exist"])

    assert result.exit_code != 0


def test_module_can_be_run_with_python_m() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "jobradar", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert result.stdout.strip() == f"jobradar {__version__}"
