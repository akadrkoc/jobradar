"""Domain model shared by every part of JobRadar.

Source adapters (NAV, Jobbnorge, ...) convert their own API responses into
these models. Everything after that step (filtering, scoring, storage, email)
only knows about ``JobPosting`` and never about source-specific fields.
"""

from datetime import date
from enum import StrEnum
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
)


class JobSource(StrEnum):
    """Where a job posting came from."""

    NAV = "nav"


class JobStatus(StrEnum):
    """Whether a posting is still open."""

    ACTIVE = "active"
    INACTIVE = "inactive"


def _empty_to_none(value: object) -> object:
    """Treat blank strings as missing values."""
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _check_web_url(value: str) -> str:
    """Accept only absolute http(s) URLs, e.g. reject 'javascript:' links."""
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("must be an absolute http(s) URL")
    return value


OptionalText = Annotated[str | None, BeforeValidator(_empty_to_none)]
NonEmptyText = Annotated[str, Field(min_length=1)]
WebUrl = Annotated[str, AfterValidator(_check_web_url)]
OptionalWebUrl = Annotated[WebUrl | None, BeforeValidator(_empty_to_none)]


class JobLocation(BaseModel):
    """One work location. Every part is optional because sources often leave
    some of them out (NAV omits the city in about a third of all ads)."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    city: OptionalText = None
    municipality: OptionalText = None
    county: OptionalText = None
    country: OptionalText = None

    @property
    def name(self) -> str | None:
        """The most specific place name available."""
        return self.city or self.municipality or self.county or self.country


class JobPosting(BaseModel):
    """A job posting in the application's own, source-independent format.

    Instances are immutable (``frozen``): to change a posting, create a new
    one with ``model_copy(update=...)``. This prevents accidental changes as
    a posting moves through the pipeline.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    source: JobSource
    external_id: NonEmptyText
    title: NonEmptyText
    company: OptionalText = None
    locations: tuple[JobLocation, ...] = ()
    url: WebUrl
    application_url: OptionalWebUrl = None
    published_at: AwareDatetime | None = None
    updated_at: AwareDatetime | None = None
    deadline: date | None = None
    deadline_text: OptionalText = None
    description: str = ""
    employment_type: OptionalText = None
    status: JobStatus

    @property
    def location(self) -> str:
        """All location names as one display string, e.g. ``"Oslo, Bærum"``."""
        names: list[str] = []
        for loc in self.locations:
            name = loc.name
            if name and name.casefold() not in (n.casefold() for n in names):
                names.append(name)
        return ", ".join(names)

    @property
    def is_active(self) -> bool:
        """``True`` if the posting is still open."""
        return self.status is JobStatus.ACTIVE
