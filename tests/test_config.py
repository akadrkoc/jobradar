"""Tests for environment variables and YAML configuration."""

from pathlib import Path

import pytest

from jobradar.config import (
    ConfigError,
    get_required_env,
    load_config,
    resolve_config_dir,
    resolve_profile_path,
)


def test_returns_value_without_surrounding_whitespace() -> None:
    assert get_required_env("NAV_TOKEN", {"NAV_TOKEN": "  abc  "}) == "abc"


@pytest.mark.parametrize("environ", [{}, {"NAV_TOKEN": ""}, {"NAV_TOKEN": "   "}])
def test_missing_or_empty_variable_raises(environ: dict[str, str]) -> None:
    with pytest.raises(ConfigError, match="NAV_TOKEN"):
        get_required_env("NAV_TOKEN", environ)


def test_reads_os_environ_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JOBRADAR_TEST_VAR", "value")

    assert get_required_env("JOBRADAR_TEST_VAR") == "value"


# --------------------------------------------------------------------------
# YAML configuration
# --------------------------------------------------------------------------

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config"

KEYWORDS_YAML = """
junior: [Junior, nyutdannet]
software: [utvikler, Java]
senior: [senior]
experience:
  max_required_years: 3
eligibility:
  - id: clearance
    label: Security clearance
    patterns: [sikkerhetsklarering]
"""
LOCATIONS_YAML = """
preferred: [Oslo, Bærum]
aliases:
  Baerum: Bærum
remote:
  accept: true
  patterns: [fully remote]
"""

SCORING_YAML = """
weights:
  junior_in_title: 40
  junior_in_description: 25
  technology: 8
  max_technology_points: 40
  graduation_year: 15
  senior_penalty: 15
"""


def write_config(tmp_path: Path, profile: str = "") -> Path:
    (tmp_path / "keywords.yaml").write_text(KEYWORDS_YAML, encoding="utf-8")
    (tmp_path / "locations.yaml").write_text(LOCATIONS_YAML, encoding="utf-8")
    (tmp_path / "scoring.yaml").write_text(SCORING_YAML, encoding="utf-8")
    (tmp_path / "profile.example.yaml").write_text(profile, encoding="utf-8")
    return tmp_path


def test_repository_configuration_is_valid() -> None:
    config = load_config(REPO_CONFIG, REPO_CONFIG / "profile.example.yaml")

    assert "junior" in config.filters.junior_keywords
    assert "oslo" in config.filters.preferred_locations
    assert config.profile.degree == "bachelor"
    assert {rule.id for rule in config.filters.eligibility_rules} >= {
        "security_clearance",
        "norwegian_native",
    }


def test_keywords_are_lower_cased_and_defaults_apply(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path))

    assert config.filters.junior_keywords == ("junior", "nyutdannet")
    assert config.filters.software_keywords == ("utvikler", "java")
    assert config.filters.preferred_locations == ("oslo", "bærum")
    assert config.filters.max_required_years == 3
    assert config.filters.location_aliases == {"baerum": "bærum"}
    rule = config.filters.eligibility_rules[0]
    assert (rule.when_required, rule.when_unclear, rule.when_preferred) == (
        "review",
        "review",
        "flag",
    )


def test_profile_overrides_and_extends_defaults(tmp_path: Path) -> None:
    profile = """
profile:
  graduation: 2027-06
  degree: bachelor
  norwegian_level: C1
filters:
  locations: [Trondheim]
  accept_remote: false
  max_required_years: 1
  require_junior_signal: true
  extra_junior_keywords: [Sommerstudent, junior]
"""
    config = load_config(write_config(tmp_path, profile))

    assert config.profile.graduation == "2027-06"
    assert config.profile.norwegian_level == "C1"
    assert config.filters.preferred_locations == ("trondheim",)
    assert config.filters.accept_remote is False
    assert config.filters.max_required_years == 1
    assert config.filters.require_junior_signal is True
    # Added, lower-cased and without duplicates.
    assert config.filters.junior_keywords == ("junior", "nyutdannet", "sommerstudent")


def test_scoring_config_combines_profile_keywords_and_weights(tmp_path: Path) -> None:
    profile = """
profile:
  graduation: 2027-06
  technologies: [Java, SQL]
filters:
  extra_junior_keywords: [sommerstudent]
"""
    scoring = load_config(write_config(tmp_path, profile)).scoring

    assert scoring.graduation_year == 2027
    assert scoring.technologies == ("java", "sql")
    assert "sommerstudent" in scoring.junior_keywords
    assert scoring.weights.junior_in_title == 40


def test_negative_weight_is_rejected(tmp_path: Path) -> None:
    write_config(tmp_path)
    path = tmp_path / "scoring.yaml"
    path.write_text(
        SCORING_YAML.replace("senior_penalty: 15", "senior_penalty: -15"),
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="senior_penalty"):
        load_config(tmp_path)


def test_empty_profile_file_uses_defaults(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, ""))

    assert config.profile.degree is None
    assert config.filters.preferred_locations == ("oslo", "bærum")


def test_missing_file_raises_config_error(tmp_path: Path) -> None:
    write_config(tmp_path)
    (tmp_path / "locations.yaml").unlink()

    with pytest.raises(ConfigError, match="locations.yaml"):
        load_config(tmp_path)


def test_invalid_yaml_raises_config_error(tmp_path: Path) -> None:
    write_config(tmp_path, "profile: [unclosed")

    with pytest.raises(ConfigError, match="not valid YAML"):
        load_config(tmp_path)


@pytest.mark.parametrize(
    ("profile", "problem"),
    [
        ("filters:\n  max_requried_years: 2\n", "max_requried_years"),
        ("profile:\n  graduation: June 2027\n", "graduation"),
        ("profile:\n  norwegian_level: fluent\n", "norwegian_level"),
        ("filters:\n  max_required_years: -1\n", "max_required_years"),
        ("- just\n- a list\n", "(file)"),
    ],
)
def test_invalid_values_name_the_problem(
    tmp_path: Path, profile: str, problem: str
) -> None:
    write_config(tmp_path, profile)

    with pytest.raises(ConfigError) as exc_info:
        load_config(tmp_path)

    assert problem in str(exc_info.value)
    assert "profile.example.yaml" in str(exc_info.value)


def test_yaml_cannot_create_python_objects(tmp_path: Path) -> None:
    write_config(tmp_path, "profile: !!python/object/apply:os.system ['echo hacked']")

    with pytest.raises(ConfigError, match="not valid YAML"):
        load_config(tmp_path)


def test_profile_path_resolution_order(tmp_path: Path) -> None:
    write_config(tmp_path)
    example = tmp_path / "profile.example.yaml"
    local = tmp_path / "profile.local.yaml"

    assert resolve_profile_path(tmp_path, {}) == example

    local.write_text("", encoding="utf-8")
    assert resolve_profile_path(tmp_path, {}) == local

    custom = tmp_path / "custom.yaml"
    assert resolve_profile_path(tmp_path, {"JOBRADAR_PROFILE": str(custom)}) == custom


def test_config_dir_from_environment() -> None:
    assert resolve_config_dir({}) == Path("config")
    assert resolve_config_dir({"JOBRADAR_CONFIG_DIR": "/etc/jobradar"}) == Path(
        "/etc/jobradar"
    )
