"""Client for NAV Arbeidsplassen's job vacancy feed (pam-stilling-feed).

Documentation: https://navikt.github.io/pam-stilling-feed/
Terms of use:  https://arbeidsplassen.nav.no/vilkar-api

The API is a *change feed*: every change to a job ad appends a new item to the
end of the feed. Behaviour verified against the live API (December 2026):

- ``GET /api/v1/feed`` with an ``If-Modified-Since`` header returns the page
  that contains changes from that moment. Without the header the feed starts
  at its very beginning (2023), so a first sync must always pass a start time.
- A page holds up to 1000 items. ``next_url`` is ``null`` on the last page.
- One ad can appear several times; its *last* item describes its current state.
- Re-requesting a page with ``If-None-Match: <ETag>`` returns ``304 Not
  Modified`` when the page has not changed.
- Inactive ads are masked (title ``"..."``) and their feed entry has no
  ``ad_content``.

The HTTP client and parsers below speak the NAV API's language. Only
:func:`to_job_posting` converts NAV data into the application's own
``JobPosting`` model, so NAV field names never leak into the rest of the code.
"""

import logging
import re
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from email.utils import format_datetime
from types import TracebackType
from typing import Any, Self
from zoneinfo import ZoneInfo

import httpx
from pydantic import ValidationError
from tenacity import (
    Retrying,
    before_sleep_log,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)
from tenacity.wait import wait_base

from jobradar import __version__
from jobradar.models import JobLocation, JobPosting, JobSource, JobStatus
from jobradar.text import html_to_text

BASE_URL = "https://pam-stilling-feed.nav.no"
FEED_PATH = "/api/v1/feed"
FEED_PAGE_PREFIX = "/api/v1/feed/"
ENTRY_PATH = "/api/v1/feedentry/{entry_id}"
PUBLIC_TOKEN_PATH = "/api/publicToken"
AD_PAGE_URL = "https://arbeidsplassen.nav.no/stillinger/stilling/{entry_id}"

# NAV is a Norwegian service: times without an offset are Norwegian local time.
NORWAY_TZ = ZoneInfo("Europe/Oslo")

# Norwegian month names (bokmål) and common abbreviations. A fixed table is
# used instead of strptime("%B") because that depends on the system locale.
NORWEGIAN_MONTHS = {
    "januar": 1, "jan": 1,
    "februar": 2, "feb": 2,
    "mars": 3, "mar": 3,
    "april": 4, "apr": 4,
    "mai": 5,
    "juni": 6, "jun": 6,
    "juli": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "oktober": 10, "okt": 10,
    "november": 11, "nov": 11,
    "desember": 12, "des": 12,
}  # fmt: skip
_NORWEGIAN_DATE = re.compile(r"(\d{1,2})\.?\s+([a-zæøå]+)\.?\s+(\d{4})")

DEFAULT_TIMEOUT = httpx.Timeout(30.0)
DEFAULT_MAX_ATTEMPTS = 4
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})

# Personal data we deliberately drop at the API boundary (data minimisation).
PERSONAL_DATA_FIELDS = frozenset({"contactList"})

_JWT_PATTERN = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*")

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------


class NavApiError(Exception):
    """Base error for everything that goes wrong when talking to NAV."""


class NavAuthError(NavApiError):
    """The token is missing, invalid or expired (HTTP 401/403)."""


class NavResponseError(NavApiError):
    """The API answered, but the response is not what we expect."""


class NavNormalizationError(NavResponseError):
    """One ad cannot be converted into a JobPosting.

    Unlike a broken feed page, this only affects a single ad, so callers can
    log it and continue with the next one.
    """


class _RetryableStatusError(NavApiError):
    """Internal: a temporary HTTP error (429/5xx) that is worth retrying."""


# --------------------------------------------------------------------------
# Data structures (NAV-specific, not the application's domain model)
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NavFeedItem:
    """One change event in the feed: "ad X now has status Y"."""

    entry_id: str
    status: str
    title: str
    business_name: str
    municipal: str
    modified_at: datetime

    @property
    def is_active(self) -> bool:
        """Only ``ACTIVE`` counts as active; unknown statuses are treated as
        inactive so we never show an ad we are unsure about."""
        return self.status == "ACTIVE"


@dataclass(frozen=True, slots=True)
class NavFeedPage:
    """One page of the feed."""

    page_id: str
    page_url: str
    next_url: str | None
    items: tuple[NavFeedItem, ...]
    etag: str | None


@dataclass(frozen=True, slots=True)
class NavFeedEntry:
    """Full details of one job ad.

    ``ad_content`` is the raw NAV ad without personal contact information.
    It is ``None`` for inactive ads, which NAV no longer publishes.
    """

    entry_id: str
    status: str
    modified_at: datetime
    ad_content: dict[str, Any] | None

    @property
    def is_active(self) -> bool:
        """See :attr:`NavFeedItem.is_active`."""
        return self.status == "ACTIVE"


@dataclass(frozen=True, slots=True)
class FeedCursor:
    """Where the next incremental sync should continue.

    Saved between runs (in the database, from a later phase onwards).
    ``etag`` is set only when ``page_url`` is a page we have already read,
    so that NAV can answer ``304 Not Modified`` if nothing has changed.
    """

    page_url: str
    etag: str | None = None


@dataclass(frozen=True, slots=True)
class FeedSyncResult:
    """Outcome of :meth:`NavClient.sync`."""

    items: tuple[NavFeedItem, ...]
    cursor: FeedCursor
    pages_fetched: int
    reached_end: bool


# --------------------------------------------------------------------------
# Pure helpers (no network): easy to unit test
# --------------------------------------------------------------------------


def to_http_date(moment: datetime) -> str:
    """Format a timezone-aware datetime as an HTTP date in GMT.

    >>> to_http_date(datetime(2026, 12, 18, 13, 0, tzinfo=UTC))
    'Fri, 18 Dec 2026 13:00:00 GMT'
    """
    if moment.tzinfo is None:
        raise ValueError("Datetime must be timezone-aware.")
    return format_datetime(moment.astimezone(UTC), usegmt=True)


def latest_by_entry(items: Iterable[NavFeedItem]) -> list[NavFeedItem]:
    """Collapse the change feed to the newest item per ad.

    The feed may contain the same ad several times (created, updated,
    deactivated...). Only the newest item tells us the ad's current state, so
    updates must be applied *before* any duplicate check.

    The result keeps the order in which each ad was first seen.
    """
    latest: dict[str, NavFeedItem] = {}
    for item in items:
        current = latest.get(item.entry_id)
        if current is None or item.modified_at >= current.modified_at:
            latest[item.entry_id] = item
    return list(latest.values())


def parse_feed_page(data: object, *, etag: str | None = None) -> NavFeedPage:
    """Validate a decoded feed page response and convert it to a NavFeedPage.

    A malformed item makes the whole page fail. Skipping it silently could
    hide an ``INACTIVE`` update and leave a removed ad visible to the user.

    Raises:
        NavResponseError: If the data does not have the expected shape.
    """
    page = _require_mapping(data, "feed page")
    raw_items = page.get("items")
    if not isinstance(raw_items, list):
        raise NavResponseError("Feed page field 'items' must be a list.")

    next_url = page.get("next_url")
    if next_url is not None:
        next_url = _require_feed_page_url(next_url, "next_url")

    return NavFeedPage(
        page_id=_require_str(page, "id"),
        page_url=_require_feed_page_url(page.get("feed_url"), "feed_url"),
        next_url=next_url,
        items=tuple(_parse_feed_item(item) for item in raw_items),
        etag=etag,
    )


def parse_feed_entry(data: object) -> NavFeedEntry:
    """Validate a decoded feed entry response and convert it to a NavFeedEntry.

    Personal contact information (``contactList``) is removed here, at the
    boundary, so it never reaches the rest of the application.

    Raises:
        NavResponseError: If the data does not have the expected shape.
    """
    entry = _require_mapping(data, "feed entry")
    raw_content = entry.get("ad_content")
    content: dict[str, Any] | None = None
    if raw_content is not None:
        content_map = _require_mapping(raw_content, "ad_content")
        content = {
            key: value
            for key, value in content_map.items()
            if key not in PERSONAL_DATA_FIELDS
        }

    return NavFeedEntry(
        entry_id=_require_str(entry, "uuid"),
        status=_require_str(entry, "status"),
        modified_at=_parse_datetime(entry.get("sistEndret"), "sistEndret"),
        ad_content=content,
    )


def _parse_feed_item(data: object) -> NavFeedItem:
    item = _require_mapping(data, "feed item")
    entry = _require_mapping(item.get("_feed_entry"), "_feed_entry")
    return NavFeedItem(
        entry_id=_require_str(item, "id"),
        status=_require_str(entry, "status"),
        title=_optional_str(entry, "title"),
        business_name=_optional_str(entry, "businessName"),
        municipal=_optional_str(entry, "municipal"),
        modified_at=_parse_datetime(item.get("date_modified"), "date_modified"),
    )


def _require_mapping(value: object, what: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise NavResponseError(f"Expected {what} to be a JSON object.")
    return value


def _require_str(data: Mapping[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise NavResponseError(f"Field '{key}' must be a non-empty string.")
    return value


def _optional_str(data: Mapping[str, Any], key: str) -> str:
    value = data.get(key)
    return value if isinstance(value, str) else ""


def _require_feed_page_url(value: object, key: str) -> str:
    # Only follow relative feed URLs. An absolute URL could send our bearer
    # token to another host.
    if not isinstance(value, str) or not value.startswith(FEED_PAGE_PREFIX):
        raise NavResponseError(f"Field '{key}' is not a valid feed page URL.")
    return value


def _parse_datetime(value: object, key: str) -> datetime:
    if not isinstance(value, str):
        raise NavResponseError(f"Field '{key}' must be a datetime string.")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise NavResponseError(f"Field '{key}' is not a valid datetime.") from exc
    if parsed.tzinfo is None:
        raise NavResponseError(f"Field '{key}' has no timezone.")
    return parsed


def _decode_json(response: httpx.Response) -> object:
    try:
        return response.json()
    except ValueError as exc:
        raise NavResponseError("NAV API returned invalid JSON.") from exc


# --------------------------------------------------------------------------
# HTTP client
# --------------------------------------------------------------------------


class NavClient:
    """Small, synchronous client for the NAV job vacancy feed.

    Use it as a context manager so the underlying connection pool is closed::

        with NavClient(token) as nav:
            result = nav.sync(since=yesterday)

    Args:
        token: Bearer token. It is only placed in the Authorization header and
            is never logged or included in error messages.
        base_url: API root; overridable for tests.
        transport: Optional httpx transport. Tests pass ``httpx.MockTransport``
            so no real network call is ever made.
        timeout: Request timeout.
        max_attempts: Total attempts for temporary failures (network errors,
            429 and 5xx responses).
        retry_wait: Tenacity wait strategy between attempts. Defaults to
            exponential backoff; tests pass ``wait_none()`` to run instantly.
    """

    def __init__(
        self,
        token: str,
        *,
        base_url: str = BASE_URL,
        transport: httpx.BaseTransport | None = None,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        retry_wait: wait_base | None = None,
    ) -> None:
        if not token.strip():
            raise ValueError("A NAV API token is required.")
        self._max_attempts = max_attempts
        self._retry_wait = retry_wait or wait_exponential(multiplier=1, max=30)
        self._http = httpx.Client(
            base_url=base_url,
            headers={
                "Authorization": f"Bearer {token.strip()}",
                "Accept": "application/json",
                "User-Agent": f"jobradar/{__version__}",
            },
            timeout=timeout,
            transport=transport,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying HTTP connection pool."""
        self._http.close()

    def get_feed_page(
        self,
        page_url: str = FEED_PATH,
        *,
        since: datetime | None = None,
        etag: str | None = None,
    ) -> NavFeedPage | None:
        """Fetch one feed page.

        Args:
            page_url: Relative URL of the page. The default is the feed start.
            since: Start the feed at this moment (sent as If-Modified-Since).
            etag: ETag from an earlier read of the same page (sent as
                If-None-Match).

        Returns:
            The page, or ``None`` if NAV answered ``304 Not Modified``.
        """
        headers: dict[str, str] = {}
        if since is not None:
            headers["If-Modified-Since"] = to_http_date(since)
        if etag is not None:
            headers["If-None-Match"] = etag

        response = self._get(page_url, headers=headers)
        if response.status_code == httpx.codes.NOT_MODIFIED:
            return None
        return parse_feed_page(
            _decode_json(response), etag=response.headers.get("ETag")
        )

    def sync(
        self,
        cursor: FeedCursor | None = None,
        *,
        since: datetime | None = None,
        max_pages: int = 50,
    ) -> FeedSyncResult:
        """Read new feed items, starting at a cursor or at a moment in time.

        Args:
            cursor: Where the previous sync stopped. If given, ``since`` is
                ignored.
            since: Start time for the very first sync (no cursor yet).
            max_pages: Safety limit on the number of pages per call.

        Returns:
            All items read (still including repeated ads, see
            :func:`latest_by_entry`) and the cursor to save for next time.

        Raises:
            ValueError: If neither ``cursor`` nor ``since`` is given; without
                a start time NAV would return the feed from 2023 onwards.
        """
        if max_pages < 1:
            raise ValueError("max_pages must be at least 1.")
        if cursor is None and since is None:
            raise ValueError("Pass a cursor or a 'since' start time.")

        if cursor is not None:
            url, etag, start = cursor.page_url, cursor.etag, None
        else:
            url, etag, start = FEED_PATH, None, since

        items: list[NavFeedItem] = []
        pages_fetched = 0
        while pages_fetched < max_pages:
            page = self.get_feed_page(url, since=start, etag=etag)
            if page is None:  # 304: nothing new since last time
                return FeedSyncResult(
                    tuple(items), FeedCursor(url, etag), pages_fetched, True
                )

            pages_fetched += 1
            items.extend(page.items)
            if page.next_url is None:
                # The last page keeps growing, so remember it with its ETag.
                cursor_out = FeedCursor(page.page_url, page.etag)
                return FeedSyncResult(tuple(items), cursor_out, pages_fetched, True)
            url, etag, start = page.next_url, None, None

        # Page limit reached: continue next time from the page we did not read.
        return FeedSyncResult(tuple(items), FeedCursor(url), pages_fetched, False)

    def get_entry(self, entry_id: str) -> NavFeedEntry | None:
        """Fetch the full details of one ad.

        Returns:
            The entry, or ``None`` if NAV no longer knows the ad (HTTP 404).

        Raises:
            ValueError: If ``entry_id`` is not a UUID. Validating it prevents
                path manipulation such as ``"../publicToken"``.
        """
        try:
            safe_id = str(uuid.UUID(entry_id))
        except ValueError as exc:
            raise ValueError(f"Invalid NAV entry id: {entry_id!r}") from exc

        response = self._get(ENTRY_PATH.format(entry_id=safe_id), allow_not_found=True)
        if response.status_code == httpx.codes.NOT_FOUND:
            return None
        return parse_feed_entry(_decode_json(response))

    def _get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        allow_not_found: bool = False,
    ) -> httpx.Response:
        """GET with retries for temporary failures and clear errors otherwise."""
        retrying = Retrying(
            stop=stop_after_attempt(self._max_attempts),
            wait=self._retry_wait,
            retry=retry_if_exception_type(
                (httpx.TransportError, _RetryableStatusError)
            ),
            before_sleep=before_sleep_log(logger, logging.WARNING),
            reraise=True,
        )
        try:
            for attempt in retrying:
                with attempt:
                    response = self._http.get(url, headers=headers)
                    if response.status_code in RETRYABLE_STATUS_CODES:
                        raise _RetryableStatusError(
                            f"NAV API returned HTTP {response.status_code} for {url}."
                        )
        except httpx.TransportError as exc:
            raise NavApiError(f"Could not reach the NAV API: {exc}") from exc
        except _RetryableStatusError as exc:
            raise NavApiError(
                f"{exc} Gave up after {self._max_attempts} attempts."
            ) from exc

        status = response.status_code
        if status in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN):
            raise NavAuthError(
                f"NAV API rejected the token (HTTP {status}). Check NAV_TOKEN."
            )
        if status == httpx.codes.NOT_FOUND and allow_not_found:
            return response
        if status not in (httpx.codes.OK, httpx.codes.NOT_MODIFIED):
            raise NavApiError(f"NAV API returned HTTP {status} for {url}.")
        return response


def fetch_public_token(
    *,
    base_url: str = BASE_URL,
    transport: httpx.BaseTransport | None = None,
) -> str:
    """Fetch NAV's rotating public token.

    For development experiments only. Production use requires a personal
    token from NAV (see the API documentation).
    """
    with httpx.Client(
        base_url=base_url, timeout=DEFAULT_TIMEOUT, transport=transport
    ) as http:
        try:
            response = http.get(PUBLIC_TOKEN_PATH)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise NavApiError(f"Could not fetch the public NAV token: {exc}") from exc

    match = _JWT_PATTERN.search(response.text)
    if match is None:
        raise NavResponseError("No token found in the public token response.")
    return match.group(0)


# --------------------------------------------------------------------------
# Normalization: NAV ad -> JobPosting
# --------------------------------------------------------------------------


def to_job_posting(entry: NavFeedEntry) -> JobPosting | None:
    """Convert a NAV feed entry into the application's ``JobPosting`` model.

    Missing or unreadable *optional* fields become ``None`` instead of failing
    the whole ad. Only problems with required data raise an error.

    Returns:
        The posting, or ``None`` if the entry has no ad content (NAV removes
        the content of inactive ads). Callers should then only update the
        status of the ad they already know.

    Raises:
        NavNormalizationError: If required data, such as the title, is missing.
    """
    content = entry.ad_content
    if content is None:
        return None

    employer = content.get("employer")
    company = employer.get("name") if isinstance(employer, Mapping) else None
    deadline, deadline_text = parse_deadline(content.get("applicationDue"))
    raw_description = content.get("description")

    try:
        return JobPosting(
            source=JobSource.NAV,
            external_id=entry.entry_id,
            title=_text_or_none(content.get("title")) or "",
            company=_text_or_none(company),
            locations=_parse_locations(content.get("workLocations")),
            url=_ad_page_url(entry.entry_id, content.get("link")),
            application_url=_web_url_or_none(content.get("applicationUrl")),
            published_at=parse_optional_datetime(content.get("published")),
            updated_at=entry.modified_at,
            deadline=deadline,
            deadline_text=deadline_text,
            description=(
                html_to_text(raw_description)
                if isinstance(raw_description, str)
                else ""
            ),
            employment_type=_text_or_none(content.get("engagementtype")),
            status=JobStatus.ACTIVE if entry.is_active else JobStatus.INACTIVE,
        )
    except ValidationError as exc:
        fields = ", ".join(str(err["loc"][0]) for err in exc.errors() if err["loc"])
        raise NavNormalizationError(
            f"NAV ad {entry.entry_id} is invalid (fields: {fields or 'unknown'})."
        ) from exc


def parse_optional_datetime(value: object) -> datetime | None:
    """Parse an ISO 8601 datetime; return ``None`` if it is missing or invalid.

    Values without an offset are interpreted as Norwegian local time, so the
    result is always timezone-aware.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        logger.debug("Ignoring invalid datetime value %r", value)
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=NORWAY_TZ)
    return parsed


def parse_deadline(value: object) -> tuple[date | None, str | None]:
    """Parse NAV's free-form ``applicationDue`` field.

    Observed formats: ``"2026-12-29T00:00:00"``, ``"2026-12-29"``,
    ``"29.12.2026"``, ``"Snarest"`` ("as soon as possible") and ``""``.
    Written Norwegian dates such as ``"15. januar 2027"`` are accepted too.

    Returns:
        ``(deadline, deadline_text)``. ``deadline`` is set when the value is a
        recognisable date. ``deadline_text`` keeps text that is not a date,
        such as ``"Snarest"``, so it can still be shown to the user.
    """
    if not isinstance(value, str) or not value.strip():
        return None, None
    text = value.strip()

    for date_format in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, date_format).date(), None
        except ValueError:
            pass

    moment = parse_optional_datetime(text)
    if moment is not None:
        return moment.astimezone(NORWAY_TZ).date(), None

    written = _parse_norwegian_date(text)
    if written is not None:
        return written, None

    return None, text


def _parse_norwegian_date(text: str) -> date | None:
    """Parse ``"15. januar 2027"`` / ``"15 jan. 2027"``; ``None`` if invalid."""
    match = _NORWEGIAN_DATE.fullmatch(text.casefold())
    if match is None:
        return None
    day, month_name, year = match.groups()
    month = NORWEGIAN_MONTHS.get(month_name)
    if month is None:
        return None
    try:
        return date(int(year), month, int(day))
    except ValueError:  # e.g. 31 February
        return None


def _parse_locations(value: object) -> tuple[JobLocation, ...]:
    if not isinstance(value, list):
        return ()
    locations: list[JobLocation] = []
    for raw in value:
        if not isinstance(raw, Mapping):
            continue
        location = JobLocation(
            city=_text_or_none(raw.get("city")),
            municipality=_text_or_none(raw.get("municipal")),
            county=_text_or_none(raw.get("county")),
            country=_text_or_none(raw.get("country")),
        )
        if location.name is not None and location not in locations:
            locations.append(location)
    return tuple(locations)


def _ad_page_url(entry_id: str, link: object) -> str:
    url = _web_url_or_none(link)
    return url or AD_PAGE_URL.format(entry_id=entry_id)


def _web_url_or_none(value: object) -> str | None:
    text = _text_or_none(value)
    if text is None or not text.lower().startswith(("http://", "https://")):
        return None
    return text


def _text_or_none(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip() or None
