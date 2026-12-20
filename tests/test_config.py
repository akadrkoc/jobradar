"""Tests for environment-based configuration."""

import pytest

from jobradar.config import ConfigError, get_required_env


def test_returns_value_without_surrounding_whitespace() -> None:
    assert get_required_env("NAV_TOKEN", {"NAV_TOKEN": "  abc  "}) == "abc"


@pytest.mark.parametrize("environ", [{}, {"NAV_TOKEN": ""}, {"NAV_TOKEN": "   "}])
def test_missing_or_empty_variable_raises(environ: dict[str, str]) -> None:
    with pytest.raises(ConfigError, match="NAV_TOKEN"):
        get_required_env("NAV_TOKEN", environ)


def test_reads_os_environ_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JOBRADAR_TEST_VAR", "value")

    assert get_required_env("JOBRADAR_TEST_VAR") == "value"
