"""Tests for converting NAV ads into JobPosting objects."""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

import pytest

from jobradar.models import JobLocation, JobSource, JobStatus
from jobradar.sources.nav import (
    NORWAY_TZ,
    NavNormalizationError,
    parse_deadline,
    parse_feed_entry,
    parse_optional_datetime,
    to_job_posting,
)

ENTRY_ID = "aaaaaaaa-0000-4000-8000-000000000001"
CET = timezone(timedelta(hours=1))


@pytest.fixture
def nav_job(load_fixture: Callable[[str], Any]) -> dict[str, Any]:
    return load_fixture("nav_job.json")


def normalize(data: dict[str, Any]):  # noqa: ANN201 - test helper
    return to_job_posting(parse_feed_entry(data))


# --------------------------------------------------------------------------
# Full conversion
# --------------------------------------------------------------------------


def test_active_ad_is_converted(nav_job: dict[str, Any]) -> None:
    job = normalize(nav_job)

    assert job is not None
    assert job.source is JobSource.NAV
    assert job.external_id == ENTRY_ID
    assert job.title == "Junior systemutvikler"
    assert job.company == "Eksempel Teknologi AS"
    assert job.locations == (
        JobLocation(city="OSLO", municipality="OSLO", county="OSLO", country="NORGE"),
    )
    assert job.url == f"https://arbeidsplassen.nav.no/stillinger/stilling/{ENTRY_ID}"
    assert job.application_url == "https://example.com/apply/123"
    assert job.published_at == datetime(2026, 12, 18, tzinfo=CET)
    assert job.updated_at == datetime(2026, 12, 18, 13, 0, 3, 925000, tzinfo=CET)
    assert job.deadline == date(2027, 1, 15)
    assert job.deadline_text is None
    assert job.employment_type == "Fast"
    assert job.status is JobStatus.ACTIVE


def test_description_html_becomes_plain_text(nav_job: dict[str, Any]) -> None:
    job = normalize(nav_job)

    assert job is not None
    assert job.description == (
        "Vi søker en nyutdannet utvikler med interesse for Java og Spring Boot. "
        "Opplæring vil bli gitt."
    )


def test_no_contact_information_reaches_the_posting(nav_job: dict[str, Any]) -> None:
    job = normalize(nav_job)

    dumped = job.model_dump_json() if job else ""
    assert "Ola Nordmann" not in dumped
    assert "ola.nordmann@example.com" not in dumped
    assert "+47" not in dumped


def test_inactive_entry_without_content_returns_none(
    load_fixture: Callable[[str], Any],
) -> None:
    assert normalize(load_fixture("nav_job_inactive.json")) is None


def test_inactive_entry_with_content_keeps_inactive_status(
    nav_job: dict[str, Any],
) -> None:
    nav_job["status"] = "INACTIVE"

    job = normalize(nav_job)

    assert job is not None
    assert job.status is JobStatus.INACTIVE


# --------------------------------------------------------------------------
# Missing and invalid fields
# --------------------------------------------------------------------------


def test_missing_optional_fields_become_none(nav_job: dict[str, Any]) -> None:
    content = nav_job["ad_content"]
    for key in (
        "employer",
        "workLocations",
        "applicationUrl",
        "applicationDue",
        "published",
        "description",
        "engagementtype",
        "link",
    ):
        del content[key]

    job = normalize(nav_job)

    assert job is not None
    assert job.company is None
    assert job.locations == ()
    assert job.application_url is None
    assert job.deadline is None and job.deadline_text is None
    assert job.published_at is None
    assert job.description == ""
    assert job.employment_type is None
    # Without a link the NAV ad page URL is built from the id.
    assert job.url == f"https://arbeidsplassen.nav.no/stillinger/stilling/{ENTRY_ID}"


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("employer", "not an object"),
        ("employer", {"name": None}),
        ("workLocations", "not a list"),
        ("workLocations", ["not an object"]),
        ("applicationUrl", ""),
        ("applicationUrl", "mailto:hr@example.com"),
        ("applicationUrl", "javascript:alert(1)"),
        ("published", "not a date"),
        ("published", 12345),
        ("description", None),
        ("engagementtype", "   "),
    ],
)
def test_invalid_optional_fields_do_not_fail_the_ad(
    nav_job: dict[str, Any], key: str, value: object
) -> None:
    nav_job["ad_content"][key] = value

    job = normalize(nav_job)

    assert job is not None
    assert job.title == "Junior systemutvikler"


@pytest.mark.parametrize("title", [None, "", "   ", 42])
def test_missing_title_raises_normalization_error(
    nav_job: dict[str, Any], title: object
) -> None:
    nav_job["ad_content"]["title"] = title

    with pytest.raises(NavNormalizationError, match="title"):
        normalize(nav_job)


def test_invalid_link_falls_back_to_nav_ad_page(nav_job: dict[str, Any]) -> None:
    nav_job["ad_content"]["link"] = "javascript:alert(1)"

    job = normalize(nav_job)

    assert job is not None
    assert job.url.startswith("https://arbeidsplassen.nav.no/stillinger/stilling/")


# --------------------------------------------------------------------------
# Locations
# --------------------------------------------------------------------------


def test_multiple_locations_are_kept_in_order(nav_job: dict[str, Any]) -> None:
    nav_job["ad_content"]["workLocations"] = [
        {"city": "FORNEBU", "municipal": "BÆRUM", "county": "AKERSHUS"},
        {"city": None, "municipal": "LILLESTRØM", "county": "AKERSHUS"},
        {"country": "NORGE", "county": "", "municipal": ""},
    ]

    job = normalize(nav_job)

    assert job is not None
    assert [loc.name for loc in job.locations] == ["FORNEBU", "LILLESTRØM", "NORGE"]
    assert job.location == "FORNEBU, LILLESTRØM, NORGE"


def test_empty_and_duplicate_locations_are_dropped(nav_job: dict[str, Any]) -> None:
    oslo = {"city": "OSLO", "municipal": "OSLO", "county": "OSLO"}
    nav_job["ad_content"]["workLocations"] = [
        oslo,
        {"city": "", "municipal": None, "address": "Gate 1"},
        dict(oslo),
    ]

    job = normalize(nav_job)

    assert job is not None
    assert len(job.locations) == 1


# --------------------------------------------------------------------------
# Deadlines and dates
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-12-29T00:00:00", (date(2026, 12, 29), None)),
        ("2026-12-29", (date(2026, 12, 29), None)),
        ("29.12.2026", (date(2026, 12, 29), None)),
        (" 29.12.2026 ", (date(2026, 12, 29), None)),
        # 23:30 UTC on 28 Dec is already 29 Dec in Norway.
        ("2026-12-28T23:30:00+00:00", (date(2026, 12, 29), None)),
        ("15. januar 2027", (date(2027, 1, 15), None)),
        ("1. mai 2027", (date(2027, 5, 1), None)),
        ("3 desember 2026", (date(2026, 12, 3), None)),
        ("15. JANUAR 2027", (date(2027, 1, 15), None)),
        ("15. jan. 2027", (date(2027, 1, 15), None)),
        ("30. sept 2027", (date(2027, 9, 30), None)),
        ("31. februar 2027", (None, "31. februar 2027")),
        ("15. januray 2027", (None, "15. januray 2027")),
        ("Søknadsfrist 15. januar 2027", (None, "Søknadsfrist 15. januar 2027")),
        ("Snarest", (None, "Snarest")),
        ("Løpende", (None, "Løpende")),
        ("31.02.2027", (None, "31.02.2027")),
        ("", (None, None)),
        ("   ", (None, None)),
        (None, (None, None)),
        (20261229, (None, None)),
    ],
)
def test_parse_deadline(raw: object, expected: tuple[date | None, str | None]) -> None:
    assert parse_deadline(raw) == expected


def test_snarest_deadline_is_kept_as_text(nav_job: dict[str, Any]) -> None:
    nav_job["ad_content"]["applicationDue"] = "Snarest"

    job = normalize(nav_job)

    assert job is not None
    assert job.deadline is None
    assert job.deadline_text == "Snarest"


def test_parse_optional_datetime_keeps_offset() -> None:
    parsed = parse_optional_datetime("2026-12-19T00:00:00.225051+01:00")

    assert parsed == datetime(2026, 12, 18, 23, 0, 0, 225051, tzinfo=UTC)


def test_parse_optional_datetime_treats_naive_values_as_oslo_time() -> None:
    parsed = parse_optional_datetime("2026-07-01T12:00:00")

    assert parsed is not None
    assert parsed.tzinfo is NORWAY_TZ
    # Summer time in Norway is UTC+2.
    assert parsed.astimezone(UTC) == datetime(2026, 7, 1, 10, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "raw", [None, "", "   ", "yesterday", 42, "2026-13-01T00:00:00"]
)
def test_parse_optional_datetime_returns_none_for_invalid_values(raw: object) -> None:
    assert parse_optional_datetime(raw) is None
