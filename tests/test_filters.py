"""Tests for the job filter."""

from datetime import date
from pathlib import Path
from typing import Any

import pytest

from jobradar.config import EligibilityRule, FilterConfig, load_config
from jobradar.filters import (
    Decision,
    JobFilter,
    KeywordMatcher,
    Requirement,
    normalize_text,
)
from jobradar.models import JobLocation, JobPosting, JobSource, JobStatus

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config"
TODAY = date(2026, 12, 20)

CONFIG = FilterConfig(
    junior_keywords=("junior", "nyutdannet", "graduate", "trainee", "0-2 års erfaring"),
    software_keywords=("utvikler", "systemutvikler", "java", "python", "sql", ".net"),
    senior_keywords=("senior", "tech lead", "løsningsarkitekt"),
    software_description_min_matches=2,
    max_required_years=2,
    preferred_locations=("oslo", "bærum", "fornebu"),
    accept_remote=True,
    remote_patterns=("fully remote", "100% remote"),
    mandatory_markers=("krav", "må ha", "minimum", "minst", "required"),
    preferred_markers=("ønskelig", "fordel", "nice to have"),
    eligibility_rules=(
        EligibilityRule(
            id="security_clearance",
            label="Security clearance",
            patterns=("sikkerhetsklarering",),
            when_required="review",
            when_unclear="review",
            when_preferred="flag",
        ),
        EligibilityRule(
            id="norwegian_fluent",
            label="Fluent Norwegian",
            patterns=("flytende norsk",),
            when_required="flag",
            when_unclear="flag",
            when_preferred="flag",
        ),
        EligibilityRule(
            id="driving",
            label="Driving licence",
            patterns=("førerkort",),
            when_required="reject",
            when_unclear="flag",
            when_preferred="flag",
        ),
    ),
)


def make_job(**overrides: Any) -> JobPosting:
    data: dict[str, Any] = {
        "source": JobSource.NAV,
        "external_id": "job-1",
        "title": "Junior utvikler",
        "company": "Fjordkode AS",
        "locations": (JobLocation(city="Oslo", municipality="Oslo"),),
        "url": "https://example.com/job-1",
        "description": "Vi søker en nyutdannet utvikler med interesse for Java.",
        "status": JobStatus.ACTIVE,
    }
    data.update(overrides)
    return JobPosting(**data)


@pytest.fixture
def job_filter() -> JobFilter:
    return JobFilter(CONFIG)


def evaluate(job_filter: JobFilter, **overrides: Any):  # noqa: ANN201 - helper
    return job_filter.evaluate(make_job(**overrides), today=TODAY)


# --------------------------------------------------------------------------
# Example postings: the main behaviour in one place
# --------------------------------------------------------------------------


def test_junior_developer_in_oslo_is_a_match(job_filter: JobFilter) -> None:
    result = evaluate(job_filter)

    assert result.decision is Decision.MATCH
    assert result.is_relevant
    assert result.matched_keywords == ("junior", "nyutdannet", "utvikler", "java")


def test_senior_title_is_rejected(job_filter: JobFilter) -> None:
    result = evaluate(
        job_filter,
        title="Senior utvikler",
        description="Du har minst 8 års erfaring med Java og SQL.",
    )

    assert result.decision is Decision.REJECT
    assert "Senior title" in result.reasons[0]


def test_junior_job_mentioning_senior_colleagues_is_still_a_match(
    job_filter: JobFilter,
) -> None:
    result = evaluate(
        job_filter,
        description="Som nyutdannet får du en senior mentor og jobber med Java.",
    )

    assert result.decision is Decision.MATCH


def test_nurse_job_is_not_a_software_job(job_filter: JobFilter) -> None:
    result = evaluate(
        job_filter,
        title="Sykepleier",
        description="Nyutdannet sykepleier søkes. Kjennskap til SQL er en fordel.",
    )

    assert result.decision is Decision.REJECT
    assert result.reasons == ("Not a software job.",)


def test_job_in_bergen_is_rejected(job_filter: JobFilter) -> None:
    result = evaluate(job_filter, locations=(JobLocation(municipality="Bergen"),))

    assert result.decision is Decision.REJECT
    assert "Bergen" in result.reasons[0]


def test_fully_remote_job_elsewhere_is_accepted(job_filter: JobFilter) -> None:
    result = evaluate(
        job_filter,
        locations=(JobLocation(city="Tromsø"),),
        description="Nyutdannet utvikler, 100% remote, Java og SQL.",
    )

    assert result.decision is Decision.MATCH
    assert result.is_remote


def test_require_junior_signal_rejects_instead_of_review() -> None:
    strict = JobFilter(CONFIG.model_copy(update={"require_junior_signal": True}))

    result = evaluate(strict, title="Systemutvikler", description="Java og SQL.")

    assert result.decision is Decision.REJECT
    assert result.reasons == ("No junior or graduate signal.",)


def test_relevant_job_without_junior_signal_needs_review(job_filter: JobFilter) -> None:
    result = evaluate(
        job_filter, title="Systemutvikler", description="Vi bruker Java og SQL."
    )

    assert result.decision is Decision.REVIEW
    assert result.reasons == ("No junior or graduate signal.",)


# --------------------------------------------------------------------------
# Status and deadline
# --------------------------------------------------------------------------


def test_inactive_job_is_rejected(job_filter: JobFilter) -> None:
    result = evaluate(job_filter, status=JobStatus.INACTIVE)

    assert result.decision is Decision.REJECT
    assert result.reasons == ("The job is no longer active.",)


@pytest.mark.parametrize(
    ("deadline", "decision"),
    [
        (date(2026, 12, 19), Decision.REJECT),  # yesterday
        (date(2026, 12, 20), Decision.MATCH),  # today: still open
        (date(2027, 1, 15), Decision.MATCH),
        (None, Decision.MATCH),  # unknown or "Snarest"
    ],
)
def test_deadline(
    job_filter: JobFilter, deadline: date | None, decision: Decision
) -> None:
    assert evaluate(job_filter, deadline=deadline).decision is decision


# --------------------------------------------------------------------------
# Location
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "location",
    [
        JobLocation(city="OSLO"),
        JobLocation(city="Fornebu", municipality="Bærum"),
        JobLocation(municipality="BÆRUM"),
        JobLocation(city="Lysaker", municipality="Bærum"),
    ],
)
def test_preferred_locations_match_city_or_municipality(
    job_filter: JobFilter, location: JobLocation
) -> None:
    assert evaluate(job_filter, locations=(location,)).decision is Decision.MATCH


def test_one_preferred_location_among_several_is_enough(job_filter: JobFilter) -> None:
    locations = (JobLocation(city="Bergen"), JobLocation(city="Oslo"))

    assert evaluate(job_filter, locations=locations).decision is Decision.MATCH


def test_county_alone_does_not_match(job_filter: JobFilter) -> None:
    # "Akershus" is far too broad; only city and municipality count.
    result = evaluate(job_filter, locations=(JobLocation(county="Oslo"),))

    assert result.decision is Decision.REJECT


@pytest.fixture
def alias_filter() -> JobFilter:
    return JobFilter(
        CONFIG.model_copy(
            update={"location_aliases": {"baerum": "bærum", "christiania": "oslo"}}
        )
    )


@pytest.mark.parametrize(
    "location",
    [
        JobLocation(city="Baerum"),
        JobLocation(municipality="BAERUM"),
        JobLocation(city="Christiania"),
    ],
)
def test_location_alias_matches_preferred_location(
    alias_filter: JobFilter, location: JobLocation
) -> None:
    assert evaluate(alias_filter, locations=(location,)).decision is Decision.MATCH


def test_alias_to_a_place_that_is_not_preferred_does_not_match() -> None:
    job_filter = JobFilter(
        CONFIG.model_copy(update={"location_aliases": {"bergn": "bergen"}})
    )

    result = evaluate(job_filter, locations=(JobLocation(city="Bergn"),))

    assert result.decision is Decision.REJECT


def test_aliases_do_not_change_normal_matching(alias_filter: JobFilter) -> None:
    assert evaluate(alias_filter).decision is Decision.MATCH  # plain "Oslo"


def test_job_without_location_needs_review(job_filter: JobFilter) -> None:
    result = evaluate(job_filter, locations=())

    assert result.decision is Decision.REVIEW
    assert "no location" in result.reasons[0]


def test_remote_is_ignored_when_not_accepted() -> None:
    job_filter = JobFilter(CONFIG.model_copy(update={"accept_remote": False}))

    result = evaluate(
        job_filter,
        locations=(JobLocation(city="Tromsø"),),
        description="Nyutdannet utvikler, fully remote.",
    )

    assert result.decision is Decision.REJECT
    assert not result.is_remote


# --------------------------------------------------------------------------
# Software relevance and keywords
# --------------------------------------------------------------------------


def test_one_software_word_in_description_is_not_enough(job_filter: JobFilter) -> None:
    result = evaluate(
        job_filter, title="Junior controller", description="Erfaring med SQL."
    )

    assert result.decision is Decision.REJECT


def test_two_software_words_in_description_are_enough(job_filter: JobFilter) -> None:
    result = evaluate(
        job_filter, title="Junior konsulent", description="Du bruker Python og SQL."
    )

    assert result.decision is Decision.MATCH


@pytest.mark.parametrize(
    "title",
    ["Forretningsutvikler", "Javascript-ekspert", "Utviklerne"],
)
def test_keywords_match_whole_words_only(job_filter: JobFilter, title: str) -> None:
    result = evaluate(job_filter, title=title, description="Nyutdannet søkes.")

    assert result.decision is Decision.REJECT


def test_dotnet_matches_inside_asp_dotnet() -> None:
    matcher = KeywordMatcher([".net"])

    assert matcher.find(normalize_text("Erfaring med ASP.NET Core")) == [".net"]
    assert matcher.find(normalize_text("Vi er et nettverk")) == []


def test_multi_word_keyword_matches_any_whitespace() -> None:
    matcher = KeywordMatcher(["0-2 års erfaring"])

    assert matcher.find(normalize_text("0–2  års\u00a0erfaring")) == [
        "0-2 års erfaring"
    ]


def test_prefix_keyword_matches_norwegian_compounds() -> None:
    matcher = KeywordMatcher(["senior*"])

    assert matcher.find("seniorrådgiver") == ["senior"]
    assert matcher.find("senior utvikler") == ["senior"]
    assert matcher.find("juniorsenior") == []  # the start must still be a word


# --------------------------------------------------------------------------
# Senior titles
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title",
    ["Senior utvikler", "SENIOR Java-utvikler", "Tech Lead – Java", "Løsningsarkitekt"],
)
def test_senior_titles_are_rejected(job_filter: JobFilter, title: str) -> None:
    assert evaluate(job_filter, title=title).decision is Decision.REJECT


def test_title_with_both_junior_and_senior_is_not_rejected(
    job_filter: JobFilter,
) -> None:
    result = evaluate(job_filter, title="Junior/Senior utvikler")

    assert result.decision is Decision.MATCH


def test_senior_word_in_description_without_junior_signal_needs_review(
    job_filter: JobFilter,
) -> None:
    result = evaluate(
        job_filter,
        title="Utvikler",
        description="Du blir en del av et team med senior utviklere. Java og SQL.",
    )

    assert result.decision is Decision.REVIEW
    assert any("senior" in reason for reason in result.reasons)


# --------------------------------------------------------------------------
# Experience: requirement vs preference
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sentence",
    [
        "Krav: minst 5 års erfaring med Java.",
        "Du må ha 3 års relevant erfaring.",
        "Minimum 4 years of professional experience.",
        "You have 5+ years of experience with Python.",
        "Vi ser etter deg med 3-5 års erfaring.",
    ],
)
def test_required_experience_without_junior_signal_is_rejected(
    job_filter: JobFilter, sentence: str
) -> None:
    result = evaluate(
        job_filter, title="Utvikler", description=f"Vi bruker Java. {sentence}"
    )

    assert result.decision is Decision.REJECT
    assert "years of experience" in result.reasons[0]


def test_required_experience_with_junior_signal_needs_review(
    job_filter: JobFilter,
) -> None:
    result = evaluate(
        job_filter,
        title="Junior utvikler",
        description="Krav: minst 3 års erfaring med Java.",
    )

    assert result.decision is Decision.REVIEW
    assert result.reasons == ("Junior signal, but asks for 3+ years of experience.",)


def test_preferred_experience_is_only_a_note(job_filter: JobFilter) -> None:
    result = evaluate(
        job_filter,
        description="Nyutdannet utvikler. 3 års erfaring med Java er en fordel.",
    )

    assert result.decision is Decision.MATCH
    assert [(n.rule_id, n.requirement) for n in result.notes] == [
        ("experience", Requirement.PREFERRED)
    ]


@pytest.mark.parametrize(
    "sentence",
    ["0-2 års erfaring.", "Minst 2 års erfaring.", "1 year of experience."],
)
def test_experience_within_the_limit_is_fine(
    job_filter: JobFilter, sentence: str
) -> None:
    result = evaluate(job_filter, description=f"Nyutdannet utvikler. {sentence} Java.")

    assert result.decision is Decision.MATCH
    assert result.notes == ()


def test_numbers_that_are_not_experience_are_ignored(job_filter: JobFilter) -> None:
    result = evaluate(
        job_filter,
        description=(
            "Nyutdannet utvikler i et selskap med 50 ansatte og 20 år på markedet."
        ),
    )

    assert result.decision is Decision.MATCH


# --------------------------------------------------------------------------
# Eligibility rules
# --------------------------------------------------------------------------


def test_required_security_clearance_needs_review(job_filter: JobFilter) -> None:
    result = evaluate(
        job_filter,
        description="Nyutdannet utvikler. Det er et krav om sikkerhetsklarering.",
    )

    assert result.decision is Decision.REVIEW
    assert result.reasons == ("Security clearance (required).",)
    note = result.notes[0]
    assert note.rule_id == "security_clearance"
    assert note.requirement is Requirement.REQUIRED
    assert note.sentence == "det er et krav om sikkerhetsklarering."


def test_preferred_security_clearance_is_only_a_note(job_filter: JobFilter) -> None:
    result = evaluate(
        job_filter,
        description="Nyutdannet utvikler. Sikkerhetsklarering er en fordel.",
    )

    assert result.decision is Decision.MATCH
    assert result.notes[0].requirement is Requirement.PREFERRED


def test_flag_rule_keeps_match_and_adds_note(job_filter: JobFilter) -> None:
    result = evaluate(
        job_filter, description="Nyutdannet utvikler. Du må ha flytende norsk."
    )

    assert result.decision is Decision.MATCH
    assert result.notes[0].label == "Fluent Norwegian"


def test_reject_rule_rejects_when_required(job_filter: JobFilter) -> None:
    result = evaluate(job_filter, description="Nyutdannet utvikler. Krav: førerkort.")

    assert result.decision is Decision.REJECT
    assert result.reasons == ("Driving licence (required).",)


def test_unclear_requirement_uses_when_unclear(job_filter: JobFilter) -> None:
    result = evaluate(job_filter, description="Nyutdannet utvikler. Førerkort.")

    assert result.decision is Decision.MATCH
    assert result.notes[0].requirement is Requirement.UNCLEAR


def test_several_review_reasons_are_all_reported(job_filter: JobFilter) -> None:
    result = evaluate(
        job_filter,
        title="Utvikler",
        locations=(),
        description="Java og SQL. Krav om sikkerhetsklarering.",
    )

    assert result.decision is Decision.REVIEW
    assert len(result.reasons) == 3


# --------------------------------------------------------------------------
# Robustness
# --------------------------------------------------------------------------


def test_empty_description_relies_on_title(job_filter: JobFilter) -> None:
    result = evaluate(job_filter, title="Junior systemutvikler", description="")

    assert result.decision is Decision.MATCH


def test_norwegian_characters_and_case(job_filter: JobFilter) -> None:
    result = evaluate(
        job_filter,
        title="NYUTDANNET SYSTEMUTVIKLER",
        locations=(JobLocation(municipality="BÆRUM"),),
        description="",
    )

    assert result.decision is Decision.MATCH


def test_filter_never_crashes_on_odd_text(job_filter: JobFilter) -> None:
    for text in ["", "...", "\n\n\n", "5", "års erfaring", "(((", "*" * 10_000]:
        evaluate(job_filter, description=text)


# --------------------------------------------------------------------------
# The configuration shipped in the repository
# --------------------------------------------------------------------------


@pytest.fixture
def default_filter() -> JobFilter:
    config = load_config(REPO_CONFIG, REPO_CONFIG / "profile.example.yaml")
    return JobFilter(config.filters)


@pytest.mark.parametrize(
    ("title", "description", "city", "decision"),
    [
        (
            "Graduate Software Engineer 2027",
            "Graduate programme for new graduates. Java, Spring Boot and AWS.",
            "Oslo",
            Decision.MATCH,
        ),
        (
            "Junior .NET-utvikler",
            "Vi søker nyutdannede. Opplæring vil bli gitt. C# og ASP.NET.",
            "Fornebu",
            Decision.MATCH,
        ),
        (
            "Senior Backend Developer",
            "10+ years of experience with Java.",
            "Oslo",
            Decision.REJECT,
        ),
        (
            "Butikkmedarbeider",
            "Deltid i butikk. Nyutdannede er velkomne.",
            "Oslo",
            Decision.REJECT,
        ),
        ("Systemutvikler", "Python, SQL og Docker.", "Asker", Decision.REVIEW),
        # Found in live NAV data (December 2026):
        ("Utvikler - seniorrådgiver", "Python og Azure.", "Oslo", Decision.REJECT),
        ("Erfarne fullstackutviklere", "Java og React.", "Oslo", Decision.REJECT),
        ("Data Engineer", "Junior role. You build pipelines.", "Oslo", Decision.MATCH),
        ("Junior utvikler", "Java og SQL.", "Baerum", Decision.MATCH),
        # "utvikler" as a verb is not a developer job...
        (
            "Vil du lede HR i en kommune som utvikler tjenester?",
            "Vi utvikler morgendagens arbeidsplass.",
            "Oslo",
            Decision.REJECT,
        ),
        # ...but a real developer ad is still found through its other words.
        ("Jobb som utvikler", "Junior. Java og SQL.", "Oslo", Decision.MATCH),
        ("Utvikler som vil bygge", "Betalingsløsninger.", "Oslo", Decision.REVIEW),
        ("Junior utvikler", "Java og React.", "Trondheim", Decision.REJECT),
    ],
)
def test_default_configuration_examples(
    default_filter: JobFilter,
    title: str,
    description: str,
    city: str,
    decision: Decision,
) -> None:
    job = make_job(
        title=title, description=description, locations=(JobLocation(city=city),)
    )

    assert default_filter.evaluate(job, today=TODAY).decision is decision
