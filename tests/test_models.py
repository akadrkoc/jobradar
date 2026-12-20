"""Tests for the JobPosting domain model."""

from datetime import UTC, date, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from jobradar.models import JobLocation, JobPosting, JobSource, JobStatus


def make_job(**overrides: Any) -> JobPosting:
    data: dict[str, Any] = {
        "source": JobSource.NAV,
        "external_id": "abc-123",
        "title": "Junior utvikler",
        "url": "https://arbeidsplassen.nav.no/stillinger/stilling/abc-123",
        "status": JobStatus.ACTIVE,
    }
    data.update(overrides)
    return JobPosting(**data)


def test_minimal_posting_uses_safe_defaults() -> None:
    job = make_job()

    assert job.company is None
    assert job.locations == ()
    assert job.location == ""
    assert job.application_url is None
    assert job.deadline is None
    assert job.description == ""
    assert job.is_active


def test_full_posting_keeps_all_values() -> None:
    published = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
    job = make_job(
        company="Fjordkode AS",
        locations=(JobLocation(city="Fornebu", municipality="Bærum"),),
        application_url="https://example.com/apply",
        published_at=published,
        deadline=date(2027, 1, 15),
        description="Vi søker en utvikler.",
        employment_type="Fast",
    )

    assert job.published_at == published
    assert job.deadline == date(2027, 1, 15)
    assert job.location == "Fornebu"


def test_posting_is_immutable() -> None:
    job = make_job()

    with pytest.raises(ValidationError):
        job.title = "Something else"  # type: ignore[misc]


def test_model_copy_creates_changed_posting() -> None:
    job = make_job()

    closed = job.model_copy(update={"status": JobStatus.INACTIVE})

    assert job.is_active
    assert not closed.is_active


def test_whitespace_is_stripped_and_blank_optional_text_becomes_none() -> None:
    job = make_job(title="  Junior utvikler  ", company="   ", employment_type="")

    assert job.title == "Junior utvikler"
    assert job.company is None
    assert job.employment_type is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title", ""),
        ("title", "   "),
        ("external_id", ""),
        ("url", "not a url"),
        ("url", "javascript:alert(1)"),
        ("url", "ftp://example.com/file"),
        ("application_url", "mailto:hr@example.com"),
        ("status", "deleted"),
        ("source", "linkedin"),
    ],
)
def test_invalid_values_are_rejected(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        make_job(**{field: value})


def test_naive_datetimes_are_rejected() -> None:
    with pytest.raises(ValidationError):
        make_job(published_at=datetime(2026, 12, 18, 9, 0))


def test_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        make_job(salary=1_000_000)


def test_location_joins_unique_names_from_multiple_locations() -> None:
    job = make_job(
        locations=(
            JobLocation(city="OSLO", municipality="OSLO"),
            JobLocation(municipality="BÆRUM", county="AKERSHUS"),
            JobLocation(city="Oslo"),
            JobLocation(county="AKERSHUS"),
        )
    )

    assert job.location == "OSLO, BÆRUM, AKERSHUS"


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        (JobLocation(city="Lysaker", municipality="Bærum"), "Lysaker"),
        (JobLocation(municipality="Bærum", county="Akershus"), "Bærum"),
        (JobLocation(county="Akershus", country="Norge"), "Akershus"),
        (JobLocation(country="Norge"), "Norge"),
        (JobLocation(), None),
    ],
)
def test_location_name_prefers_most_specific_part(
    location: JobLocation, expected: str | None
) -> None:
    assert location.name == expected


def test_status_values_are_plain_strings() -> None:
    # StrEnum values can be stored in SQLite and compared with text directly.
    assert JobStatus.ACTIVE == "active"
    assert JobSource("nav") is JobSource.NAV
