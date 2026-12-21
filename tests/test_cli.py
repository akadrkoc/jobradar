"""Offline tests for the command-line interface."""

import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from jobradar import __version__, cli
from jobradar.cli import app
from jobradar.sources.nav import NavClient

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


# --------------------------------------------------------------------------
# fetch
# --------------------------------------------------------------------------

FEED_PAGE_2 = "/api/v1/feed/22222222-2222-4222-8222-222222222222"
REPO_CONFIG = Path(__file__).resolve().parents[1] / "config"


def _fake_nav_factory(load_fixture, requests: list):
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/api/v1/feed":
            return httpx.Response(200, json=load_fixture("nav_feed.json"))
        return httpx.Response(200, json=load_fixture("nav_feed_last.json"))

    def factory(token: str) -> NavClient:
        return NavClient(token, transport=httpx.MockTransport(handler))

    return factory


def test_fetch_prints_summary(monkeypatch: pytest.MonkeyPatch, load_fixture) -> None:
    requests: list[httpx.Request] = []
    monkeypatch.setenv("NAV_TOKEN", "cli-test-token")
    monkeypatch.setattr(
        cli, "make_nav_client", _fake_nav_factory(load_fixture, requests)
    )

    result = runner.invoke(app, ["fetch", "--since-hours", "6"])

    assert result.exit_code == 0, result.output
    assert "Pages fetched:  2" in result.output
    assert "Feed items:     4" in result.output
    assert "Unique ads:     3" in result.output
    assert "Active ads:     2" in result.output
    assert "Inactive ads:   1" in result.output
    assert "Junior systemutvikler | Eksempel Teknologi AS | Oslo" in result.output
    # The deactivated ad must not be listed.
    assert "Bærum" not in result.output
    assert "cli-test-token" not in result.output
    assert [r.url.path for r in requests] == ["/api/v1/feed", FEED_PAGE_2]


def test_fetch_reports_when_more_pages_exist(
    monkeypatch: pytest.MonkeyPatch, load_fixture
) -> None:
    monkeypatch.setenv("NAV_TOKEN", "cli-test-token")
    monkeypatch.setattr(cli, "make_nav_client", _fake_nav_factory(load_fixture, []))

    result = runner.invoke(app, ["fetch", "--max-pages", "1"])

    assert result.exit_code == 0, result.output
    assert "More changes are available" in result.output


def test_fetch_without_token_fails_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NAV_TOKEN", raising=False)

    result = runner.invoke(app, ["fetch"])

    assert result.exit_code == 1
    assert "NAV_TOKEN is not set" in result.output
    assert "Traceback" not in result.output


def test_fetch_with_public_token_flag(
    monkeypatch: pytest.MonkeyPatch, load_fixture
) -> None:
    requests: list[httpx.Request] = []
    monkeypatch.delenv("NAV_TOKEN", raising=False)
    monkeypatch.setattr(cli, "fetch_public_token", lambda: "public-dev-token")
    monkeypatch.setattr(
        cli, "make_nav_client", _fake_nav_factory(load_fixture, requests)
    )

    result = runner.invoke(app, ["fetch", "--public-token"])

    assert result.exit_code == 0, result.output
    assert requests[0].headers["Authorization"] == "Bearer public-dev-token"


def test_fetch_rejects_invalid_options() -> None:
    result = runner.invoke(app, ["fetch", "--since-hours", "0"])

    assert result.exit_code == 2


def test_fetch_details_prints_normalized_job(
    monkeypatch: pytest.MonkeyPatch, load_fixture
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/feed":
            return httpx.Response(200, json=load_fixture("nav_feed.json"))
        if path == FEED_PAGE_2:
            return httpx.Response(200, json=load_fixture("nav_feed_last.json"))
        if path.endswith("aaaaaaaa-0000-4000-8000-000000000001"):
            return httpx.Response(200, json=load_fixture("nav_job.json"))
        return httpx.Response(404)

    monkeypatch.setenv("NAV_TOKEN", "cli-test-token")
    monkeypatch.setenv("JOBRADAR_CONFIG_DIR", str(REPO_CONFIG))
    monkeypatch.setenv("JOBRADAR_PROFILE", str(REPO_CONFIG / "profile.example.yaml"))
    monkeypatch.setattr(
        cli,
        "make_nav_client",
        lambda token: NavClient(token, transport=httpx.MockTransport(handler)),
    )

    result = runner.invoke(app, ["fetch", "--details"])

    assert result.exit_code == 0, result.output
    assert "Company:   Eksempel Teknologi AS" in result.output
    assert "Deadline:  2027-01-15" in result.output
    assert "Apply:     https://example.com/apply/123" in result.output
    # The second active ad returns 404 in this test.
    assert "Graduate Software Engineer 2027: no longer available" in result.output
    assert "Ola Nordmann" not in result.output
    assert "Decision:  MATCH" in result.output
    # Junior title (40) + java and spring boot (2 x 8) + "2027" is not in the ad.
    assert "Score:     56/100" in result.output
    assert "Keywords:  junior, nyutdannet, opplæring vil bli gitt" in result.output


def test_fetch_details_with_invalid_config_fails_cleanly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("NAV_TOKEN", "cli-test-token")
    monkeypatch.setenv("JOBRADAR_CONFIG_DIR", str(tmp_path))  # empty directory

    result = runner.invoke(app, ["fetch", "--details"])

    assert result.exit_code == 1
    assert "Configuration file not found" in result.output
    assert "Traceback" not in result.output
