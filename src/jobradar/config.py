"""Application configuration.

Secrets (tokens, passwords) come from environment variables.
Preferences come from YAML files in the ``config/`` directory:

- ``keywords.yaml``, ``locations.yaml`` and ``scoring.yaml``: shared defaults,
  committed.
- ``profile.local.yaml``: personal settings, Git-ignored. If it does not
  exist, ``profile.example.yaml`` is used so a fresh clone works at once.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from email.utils import getaddresses
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

CONFIG_DIR_ENV = "JOBRADAR_CONFIG_DIR"
PROFILE_ENV = "JOBRADAR_PROFILE"
DEFAULT_CONFIG_DIR = Path("config")


class ConfigError(Exception):
    """Raised when required configuration is missing or invalid."""


# --------------------------------------------------------------------------
# Environment variables
# --------------------------------------------------------------------------


def get_required_env(name: str, environ: Mapping[str, str] | None = None) -> str:
    """Return the value of a required environment variable.

    Args:
        name: Name of the environment variable, for example ``"NAV_TOKEN"``.
        environ: Mapping to read from. Defaults to ``os.environ``; tests pass
            their own dictionary so they never depend on the real environment.

    Raises:
        ConfigError: If the variable is missing or empty. The error message
            names the variable but never contains its value.
    """
    env = os.environ if environ is None else environ
    value = env.get(name, "").strip()
    if not value:
        raise ConfigError(
            f"Environment variable {name} is not set. See .env.example for help."
        )
    return value


@dataclass(frozen=True, slots=True)
class SmtpSettings:
    """How to send email. The password is hidden from ``repr()`` and logs."""

    host: str
    port: int
    username: str
    password: str = field(repr=False)
    sender: str
    recipients: tuple[str, ...]


def load_smtp_settings(environ: Mapping[str, str] | None = None) -> SmtpSettings:
    """Read the ``SMTP_*`` and ``EMAIL_*`` environment variables.

    ``EMAIL_TO`` may hold several addresses separated by commas.

    Raises:
        ConfigError: If a variable is missing or invalid.
    """
    port = get_required_env("SMTP_PORT", environ)
    if not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ConfigError("SMTP_PORT must be a number between 1 and 65535.")
    sender = _addresses("EMAIL_FROM", environ)
    if len(sender) != 1:
        raise ConfigError("EMAIL_FROM must be a single email address.")
    return SmtpSettings(
        host=get_required_env("SMTP_HOST", environ),
        port=int(port),
        username=get_required_env("SMTP_USERNAME", environ),
        password=get_required_env("SMTP_PASSWORD", environ),
        sender=sender[0],
        recipients=_addresses("EMAIL_TO", environ),
    )


def _addresses(name: str, environ: Mapping[str, str] | None) -> tuple[str, ...]:
    value = get_required_env(name, environ)
    addresses = tuple(address for _, address in getaddresses([value]))
    # A line break could smuggle extra headers into the email.
    if any(char in value for char in "\r\n") or not all(
        local and domain
        for local, _, domain in (address.rpartition("@") for address in addresses)
    ):
        raise ConfigError(f"{name} is not a valid email address.")
    return addresses


# --------------------------------------------------------------------------
# Models
# --------------------------------------------------------------------------

Keyword = Annotated[
    str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=1)
]
Action = Literal["flag", "review", "reject"]


class _Strict(BaseModel):
    # extra="forbid" turns a typo such as "max_requried_years" into an error
    # instead of a silently ignored setting.
    model_config = ConfigDict(frozen=True, extra="forbid")


class EligibilityRule(_Strict):
    """A requirement that may make a job unsuitable, e.g. security clearance."""

    id: str
    label: str
    patterns: tuple[Keyword, ...] = Field(min_length=1)
    when_required: Action = "review"
    when_unclear: Action = "review"
    when_preferred: Action = "flag"


class FilterConfig(_Strict):
    """Everything the job filter needs, after merging all YAML files."""

    junior_keywords: tuple[Keyword, ...]
    software_keywords: tuple[Keyword, ...] = Field(min_length=1)
    senior_keywords: tuple[Keyword, ...] = ()
    software_description_min_matches: int = Field(default=2, ge=1)
    software_ignore_phrases: tuple[Keyword, ...] = ()
    max_required_years: int = Field(default=2, ge=0)
    require_junior_signal: bool = False
    preferred_locations: tuple[Keyword, ...] = ()
    # Other spellings of a place, e.g. {"baerum": "bærum"}. Keys and values
    # are lower-case.
    location_aliases: dict[Keyword, Keyword] = {}
    accept_remote: bool = True
    remote_patterns: tuple[Keyword, ...] = ()
    mandatory_markers: tuple[Keyword, ...] = ()
    preferred_markers: tuple[Keyword, ...] = ()
    eligibility_rules: tuple[EligibilityRule, ...] = ()


class Profile(_Strict):
    """Personal facts about the job seeker (used for scoring in Phase 6)."""

    graduation: str | None = Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    degree: Literal["none", "vocational", "bachelor", "master", "phd"] | None = None
    norwegian_level: Literal["A1", "A2", "B1", "B2", "C1", "C2", "native"] | None = None
    technologies: tuple[Keyword, ...] = ()


class ScoringWeights(_Strict):
    """Points for each signal. Penalties are positive and get subtracted."""

    junior_in_title: int = Field(ge=0)
    junior_in_description: int = Field(ge=0)
    technology: int = Field(ge=0)
    max_technology_points: int = Field(ge=0)
    graduation_year: int = Field(ge=0)
    senior_penalty: int = Field(ge=0)


class ScoringConfig(_Strict):
    """Everything ``score_job`` needs, after merging all YAML files."""

    junior_keywords: tuple[Keyword, ...]
    senior_keywords: tuple[Keyword, ...] = ()
    technologies: tuple[Keyword, ...] = ()
    graduation_year: int | None = None
    weights: ScoringWeights


class AppConfig(_Strict):
    """The complete, validated configuration."""

    filters: FilterConfig
    scoring: ScoringConfig
    profile: Profile
    profile_path: Path


# ---- raw file shapes ------------------------------------------------------


class _Experience(_Strict):
    max_required_years: int = Field(default=2, ge=0)
    require_junior_signal: bool = False


class _Markers(_Strict):
    mandatory: tuple[Keyword, ...] = ()
    preferred: tuple[Keyword, ...] = ()


class _KeywordsFile(_Strict):
    junior: tuple[Keyword, ...]
    software: tuple[Keyword, ...] = Field(min_length=1)
    senior: tuple[Keyword, ...] = ()
    software_description_min_matches: int = Field(default=2, ge=1)
    software_ignore_phrases: tuple[Keyword, ...] = ()
    experience: _Experience = _Experience()
    requirement_markers: _Markers = _Markers()
    eligibility: tuple[EligibilityRule, ...] = ()


class _Remote(_Strict):
    accept: bool = True
    patterns: tuple[Keyword, ...] = ()


class _LocationsFile(_Strict):
    preferred: tuple[Keyword, ...] = ()
    aliases: dict[Keyword, Keyword] = {}
    remote: _Remote = _Remote()


class _ScoringFile(_Strict):
    weights: ScoringWeights


class _ProfileFilters(_Strict):
    locations: tuple[Keyword, ...] | None = None
    accept_remote: bool | None = None
    max_required_years: int | None = Field(default=None, ge=0)
    require_junior_signal: bool | None = None
    extra_junior_keywords: tuple[Keyword, ...] = ()
    extra_software_keywords: tuple[Keyword, ...] = ()
    extra_senior_keywords: tuple[Keyword, ...] = ()


class _ProfileFile(_Strict):
    profile: Profile = Profile()
    filters: _ProfileFilters = _ProfileFilters()


# --------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------


def resolve_config_dir(environ: Mapping[str, str] | None = None) -> Path:
    """``$JOBRADAR_CONFIG_DIR`` if set, otherwise ``./config``."""
    env = os.environ if environ is None else environ
    value = env.get(CONFIG_DIR_ENV, "").strip()
    return Path(value) if value else DEFAULT_CONFIG_DIR


def resolve_profile_path(
    config_dir: Path, environ: Mapping[str, str] | None = None
) -> Path:
    """Pick the profile file: ``$JOBRADAR_PROFILE``, the local profile, or
    the example profile, in that order."""
    env = os.environ if environ is None else environ
    value = env.get(PROFILE_ENV, "").strip()
    if value:
        return Path(value)
    local = config_dir / "profile.local.yaml"
    return local if local.exists() else config_dir / "profile.example.yaml"


def load_config(
    config_dir: Path | None = None,
    profile_path: Path | None = None,
) -> AppConfig:
    """Load, validate and merge all configuration files.

    The profile can replace the location list and limits, and *add* keywords
    to the shared lists.

    Raises:
        ConfigError: With the file name and the invalid fields, if a file is
            missing, is not valid YAML or does not match the expected shape.
    """
    config_dir = config_dir or resolve_config_dir()
    profile_path = profile_path or resolve_profile_path(config_dir)

    keywords = _load_file(config_dir / "keywords.yaml", _KeywordsFile)
    locations = _load_file(config_dir / "locations.yaml", _LocationsFile)
    scoring_file = _load_file(config_dir / "scoring.yaml", _ScoringFile)
    personal = _load_file(profile_path, _ProfileFile)
    overrides = personal.filters

    def _first_set[T](override: T | None, default: T) -> T:
        return default if override is None else override

    filters = FilterConfig(
        junior_keywords=_unique(keywords.junior + overrides.extra_junior_keywords),
        software_keywords=_unique(
            keywords.software + overrides.extra_software_keywords
        ),
        senior_keywords=_unique(keywords.senior + overrides.extra_senior_keywords),
        software_description_min_matches=keywords.software_description_min_matches,
        software_ignore_phrases=keywords.software_ignore_phrases,
        max_required_years=_first_set(
            overrides.max_required_years, keywords.experience.max_required_years
        ),
        require_junior_signal=_first_set(
            overrides.require_junior_signal, keywords.experience.require_junior_signal
        ),
        preferred_locations=_first_set(overrides.locations, locations.preferred),
        location_aliases=locations.aliases,
        accept_remote=_first_set(overrides.accept_remote, locations.remote.accept),
        remote_patterns=locations.remote.patterns,
        mandatory_markers=keywords.requirement_markers.mandatory,
        preferred_markers=keywords.requirement_markers.preferred,
        eligibility_rules=keywords.eligibility,
    )
    graduation = personal.profile.graduation
    scoring = ScoringConfig(
        junior_keywords=filters.junior_keywords,
        senior_keywords=filters.senior_keywords,
        technologies=personal.profile.technologies,
        graduation_year=int(graduation[:4]) if graduation else None,
        weights=scoring_file.weights,
    )
    return AppConfig(
        filters=filters,
        scoring=scoring,
        profile=personal.profile,
        profile_path=profile_path,
    )


def _load_file[M: BaseModel](path: Path, model: type[M]) -> M:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"Configuration file not found: {path}") from exc

    try:
        # safe_load only builds plain data (dicts, lists, strings...).
        # yaml.load could construct arbitrary Python objects from the file.
        data: Any = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from exc

    try:
        return model.model_validate(data or {})
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in err['loc']) or '(file)'}: {err['msg']}"
            for err in exc.errors()
        )
        raise ConfigError(f"{path} is invalid: {problems}") from exc


def _unique(values: tuple[str, ...]) -> tuple[str, ...]:
    """Remove duplicates but keep the original order."""
    return tuple(dict.fromkeys(values))
