"""Tests for the NAV pam-stilling-feed client.

No test talks to the real API: every HTTP call goes to an httpx.MockTransport.
"""

import copy
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import httpx
import pytest
from tenacity import wait_none

from jobradar.sources.nav import (
    FeedCursor,
    NavApiError,
    NavAuthError,
    NavClient,
    NavFeedItem,
    NavResponseError,
    fetch_public_token,
    latest_by_entry,
    parse_feed_entry,
    parse_feed_page,
    to_http_date,
)

TOKEN = "secret-test-token"
PAGE_1 = "/api/v1/feed/11111111-1111-4111-8111-111111111111"
PAGE_2 = "/api/v1/feed/22222222-2222-4222-8222-222222222222"
ENTRY_ID = "aaaaaaaa-0000-4000-8000-000000000001"
SINCE = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)

Handler = Callable[[httpx.Request], httpx.Response]


class FakeNav:
    """Records requests and answers them with queued responses per path."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self._responses: dict[str, list[httpx.Response | Exception]] = {}

    def add(self, path: str, *responses: httpx.Response | Exception) -> None:
        self._responses.setdefault(path, []).extend(responses)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        queue = self._responses.get(request.url.path)
        if not queue:
            return httpx.Response(500, text=f"unexpected request {request.url}")
        response = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(response, Exception):
            raise response
        return response

    def client(self, max_attempts: int = 4) -> NavClient:
        return NavClient(
            TOKEN,
            transport=httpx.MockTransport(self.handler),
            max_attempts=max_attempts,
            retry_wait=wait_none(),
        )


@pytest.fixture
def nav() -> FakeNav:
    return FakeNav()


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------


def test_parse_feed_page_reads_all_fields(load_fixture: Callable[[str], Any]) -> None:
    page = parse_feed_page(load_fixture("nav_feed.json"), etag="etag-1")

    assert page.page_id == "11111111-1111-4111-8111-111111111111"
    assert page.page_url == PAGE_1
    assert page.next_url == PAGE_2
    assert page.etag == "etag-1"
    assert len(page.items) == 3

    first = page.items[0]
    assert first.entry_id == ENTRY_ID
    assert first.title == "Junior systemutvikler"
    assert first.business_name == "Eksempel Teknologi AS"
    assert first.is_active
    assert first.modified_at == datetime(
        2026, 12, 18, 13, 0, 3, 925578, tzinfo=timezone(timedelta(hours=1))
    )


def test_parse_feed_page_keeps_norwegian_characters(
    load_fixture: Callable[[str], Any],
) -> None:
    page = parse_feed_page(load_fixture("nav_feed.json"))

    assert page.items[1].title == "Utvikler – Bærum"
    assert page.items[1].business_name == "Fjordkode Ærlig Økonomi AS"
    assert page.items[1].municipal == "BÆRUM"


def test_parse_last_page_has_no_next_url(load_fixture: Callable[[str], Any]) -> None:
    page = parse_feed_page(load_fixture("nav_feed_last.json"))

    assert page.next_url is None


def test_inactive_item_is_not_active(load_fixture: Callable[[str], Any]) -> None:
    page = parse_feed_page(load_fixture("nav_feed.json"))

    inactive = page.items[2]
    assert inactive.status == "INACTIVE"
    assert not inactive.is_active
    assert inactive.business_name == ""


def test_unknown_status_is_treated_as_inactive(
    load_fixture: Callable[[str], Any],
) -> None:
    data = load_fixture("nav_feed.json")
    data["items"][0]["_feed_entry"]["status"] = "SOMETHING_NEW"

    assert not parse_feed_page(data).items[0].is_active


def test_missing_optional_item_fields_become_empty_strings(
    load_fixture: Callable[[str], Any],
) -> None:
    data = load_fixture("nav_feed.json")
    entry = data["items"][0]["_feed_entry"]
    del entry["title"], entry["businessName"], entry["municipal"]

    item = parse_feed_page(data).items[0]

    assert (item.title, item.business_name, item.municipal) == ("", "", "")


def _break(data: dict[str, Any], mutate: Callable[[dict[str, Any]], None]) -> Any:
    broken = copy.deepcopy(data)
    mutate(broken)
    return broken


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda d: d.pop("items"), id="missing items"),
        pytest.param(lambda d: d.update(items="not a list"), id="items not a list"),
        pytest.param(lambda d: d.pop("id"), id="missing page id"),
        pytest.param(lambda d: d["items"][0].pop("id"), id="missing item id"),
        pytest.param(lambda d: d["items"][0].pop("_feed_entry"), id="missing entry"),
        pytest.param(
            lambda d: d["items"][0]["_feed_entry"].pop("status"), id="missing status"
        ),
        pytest.param(
            lambda d: d["items"][0].update(date_modified="yesterday"),
            id="invalid date",
        ),
        pytest.param(
            lambda d: d["items"][0].update(date_modified="2026-12-18T13:00:00"),
            id="date without timezone",
        ),
        pytest.param(
            lambda d: d.update(next_url="https://evil.example.com/api/v1/feed/x"),
            id="next_url on another host",
        ),
        pytest.param(lambda d: d.update(feed_url=None), id="missing feed_url"),
    ],
)
def test_malformed_feed_page_raises(
    load_fixture: Callable[[str], Any], mutate: Callable[[dict[str, Any]], None]
) -> None:
    with pytest.raises(NavResponseError):
        parse_feed_page(_break(load_fixture("nav_feed.json"), mutate))


@pytest.mark.parametrize("data", [None, [], "text", 42])
def test_feed_page_that_is_not_an_object_raises(data: object) -> None:
    with pytest.raises(NavResponseError):
        parse_feed_page(data)


def test_parse_feed_entry_removes_contact_information(
    load_fixture: Callable[[str], Any],
) -> None:
    entry = parse_feed_entry(load_fixture("nav_job.json"))

    assert entry.entry_id == ENTRY_ID
    assert entry.is_active
    assert entry.ad_content is not None
    assert entry.ad_content["title"] == "Junior systemutvikler"
    assert "contactList" not in entry.ad_content
    assert "ola.nordmann" not in repr(entry)


def test_parse_inactive_feed_entry_has_no_content(
    load_fixture: Callable[[str], Any],
) -> None:
    entry = parse_feed_entry(load_fixture("nav_job_inactive.json"))

    assert entry.status == "INACTIVE"
    assert not entry.is_active
    assert entry.ad_content is None


def test_parse_feed_entry_rejects_non_object_content(
    load_fixture: Callable[[str], Any],
) -> None:
    data = load_fixture("nav_job.json")
    data["ad_content"] = ["not", "an", "object"]

    with pytest.raises(NavResponseError):
        parse_feed_entry(data)


# --------------------------------------------------------------------------
# Pure helpers
# --------------------------------------------------------------------------


def test_to_http_date_converts_to_gmt() -> None:
    oslo_time = datetime(2026, 12, 18, 14, 0, tzinfo=timezone(timedelta(hours=1)))

    assert to_http_date(oslo_time) == "Fri, 18 Dec 2026 13:00:00 GMT"


def test_to_http_date_rejects_naive_datetime() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        to_http_date(datetime(2026, 12, 18, 13, 0))


def _item(entry_id: str, status: str, minute: int) -> NavFeedItem:
    return NavFeedItem(
        entry_id=entry_id,
        status=status,
        title="t",
        business_name="b",
        municipal="OSLO",
        modified_at=datetime(2026, 12, 18, 13, minute, tzinfo=UTC),
    )


def test_latest_by_entry_applies_updates_before_deduplication() -> None:
    items = [
        _item("a", "ACTIVE", 0),
        _item("b", "ACTIVE", 1),
        _item("a", "INACTIVE", 2),
    ]

    latest = latest_by_entry(items)

    assert [(i.entry_id, i.status) for i in latest] == [
        ("a", "INACTIVE"),
        ("b", "ACTIVE"),
    ]


def test_latest_by_entry_ignores_older_item_arriving_later() -> None:
    items = [_item("a", "INACTIVE", 5), _item("a", "ACTIVE", 1)]

    assert latest_by_entry(items)[0].status == "INACTIVE"


def test_latest_by_entry_prefers_later_item_on_equal_timestamps() -> None:
    # The feed is append-only, so of two items with the same timestamp the one
    # that comes later in the feed is the newer event. With '>' instead of
    # '>=' the first (stale) item would win and this test would fail.
    items = [_item("a", "ACTIVE", 7), _item("a", "INACTIVE", 7)]

    assert latest_by_entry(items)[0].status == "INACTIVE"


def test_latest_by_entry_handles_empty_input() -> None:
    assert latest_by_entry([]) == []


# --------------------------------------------------------------------------
# HTTP: single page
# --------------------------------------------------------------------------


def test_get_feed_page_sends_auth_and_start_time(
    nav: FakeNav, load_fixture: Callable[[str], Any]
) -> None:
    nav.add("/api/v1/feed", httpx.Response(200, json=load_fixture("nav_feed.json")))

    with nav.client() as client:
        page = client.get_feed_page(since=SINCE)

    assert page is not None
    request = nav.requests[0]
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert request.headers["Accept"] == "application/json"
    assert request.headers["If-Modified-Since"] == "Fri, 18 Dec 2026 12:00:00 GMT"
    assert "If-None-Match" not in request.headers


def test_get_feed_page_returns_none_when_not_modified(nav: FakeNav) -> None:
    nav.add(PAGE_2, httpx.Response(304))

    with nav.client() as client:
        page = client.get_feed_page(PAGE_2, etag="etag-2")

    assert page is None
    assert nav.requests[0].headers["If-None-Match"] == "etag-2"


def test_get_feed_page_stores_etag_from_response(
    nav: FakeNav, load_fixture: Callable[[str], Any]
) -> None:
    nav.add(
        PAGE_2,
        httpx.Response(
            200, json=load_fixture("nav_feed_last.json"), headers={"ETag": "e2"}
        ),
    )

    with nav.client() as client:
        page = client.get_feed_page(PAGE_2)

    assert page is not None
    assert page.etag == "e2"


def test_invalid_json_raises_response_error(nav: FakeNav) -> None:
    nav.add("/api/v1/feed", httpx.Response(200, text="<html>not json</html>"))

    with nav.client() as client, pytest.raises(NavResponseError, match="invalid JSON"):
        client.get_feed_page(since=SINCE)


# --------------------------------------------------------------------------
# HTTP: pagination and incremental sync
# --------------------------------------------------------------------------


def test_sync_follows_next_url_until_the_last_page(
    nav: FakeNav, load_fixture: Callable[[str], Any]
) -> None:
    nav.add("/api/v1/feed", httpx.Response(200, json=load_fixture("nav_feed.json")))
    nav.add(
        PAGE_2,
        httpx.Response(
            200, json=load_fixture("nav_feed_last.json"), headers={"ETag": "e2"}
        ),
    )

    with nav.client() as client:
        result = client.sync(since=SINCE)

    assert [r.url.path for r in nav.requests] == ["/api/v1/feed", PAGE_2]
    # The start time only applies to the first request.
    assert "If-Modified-Since" not in nav.requests[1].headers
    assert result.pages_fetched == 2
    assert len(result.items) == 4
    assert result.reached_end
    assert result.cursor == FeedCursor(PAGE_2, "e2")


def test_sync_from_cursor_with_no_changes_returns_nothing(nav: FakeNav) -> None:
    nav.add(PAGE_2, httpx.Response(304))
    cursor = FeedCursor(PAGE_2, "e2")

    with nav.client() as client:
        result = client.sync(cursor)

    assert result.items == ()
    assert result.pages_fetched == 0
    assert result.reached_end
    assert result.cursor == cursor


def test_sync_from_cursor_reads_new_items_on_changed_page(
    nav: FakeNav, load_fixture: Callable[[str], Any]
) -> None:
    nav.add(
        PAGE_2,
        httpx.Response(
            200, json=load_fixture("nav_feed_last.json"), headers={"ETag": "e3"}
        ),
    )

    with nav.client() as client:
        result = client.sync(FeedCursor(PAGE_2, "e2"), since=SINCE)

    assert nav.requests[0].headers["If-None-Match"] == "e2"
    assert "If-Modified-Since" not in nav.requests[0].headers  # cursor wins
    assert len(result.items) == 1
    assert result.cursor == FeedCursor(PAGE_2, "e3")


def test_sync_stops_at_max_pages_and_resumes_from_unread_page(
    nav: FakeNav, load_fixture: Callable[[str], Any]
) -> None:
    nav.add("/api/v1/feed", httpx.Response(200, json=load_fixture("nav_feed.json")))

    with nav.client() as client:
        result = client.sync(since=SINCE, max_pages=1)

    assert len(nav.requests) == 1
    assert not result.reached_end
    # No ETag: the next sync must read page 2 in full, not expect a 304.
    assert result.cursor == FeedCursor(PAGE_2, None)


def test_sync_without_cursor_or_since_is_rejected(nav: FakeNav) -> None:
    with nav.client() as client, pytest.raises(ValueError, match="since"):
        client.sync()

    assert nav.requests == []


def test_sync_rejects_non_positive_max_pages(nav: FakeNav) -> None:
    with nav.client() as client, pytest.raises(ValueError, match="max_pages"):
        client.sync(since=SINCE, max_pages=0)


# --------------------------------------------------------------------------
# HTTP: feed entries
# --------------------------------------------------------------------------


def test_get_entry_returns_details(
    nav: FakeNav, load_fixture: Callable[[str], Any]
) -> None:
    nav.add(
        f"/api/v1/feedentry/{ENTRY_ID}",
        httpx.Response(200, json=load_fixture("nav_job.json")),
    )

    with nav.client() as client:
        entry = client.get_entry(ENTRY_ID)

    assert entry is not None
    assert entry.ad_content is not None
    assert entry.ad_content["applicationUrl"] == "https://example.com/apply/123"


def test_get_entry_returns_none_when_not_found(nav: FakeNav) -> None:
    nav.add(f"/api/v1/feedentry/{ENTRY_ID}", httpx.Response(404))

    with nav.client() as client:
        assert client.get_entry(ENTRY_ID) is None


@pytest.mark.parametrize("bad_id", ["../publicToken", "", "abc", "1 OR 1=1"])
def test_get_entry_rejects_invalid_ids_without_calling_api(
    nav: FakeNav, bad_id: str
) -> None:
    with nav.client() as client, pytest.raises(ValueError):
        client.get_entry(bad_id)

    assert nav.requests == []


# --------------------------------------------------------------------------
# HTTP: errors and retries
# --------------------------------------------------------------------------


@pytest.mark.parametrize("status", [401, 403])
def test_auth_errors_are_not_retried(nav: FakeNav, status: int) -> None:
    nav.add("/api/v1/feed", httpx.Response(status))

    with nav.client() as client, pytest.raises(NavAuthError) as exc_info:
        client.get_feed_page(since=SINCE)

    assert len(nav.requests) == 1
    assert TOKEN not in str(exc_info.value)


def test_unexpected_client_error_is_not_retried(nav: FakeNav) -> None:
    nav.add("/api/v1/feed", httpx.Response(400))

    with nav.client() as client, pytest.raises(NavApiError, match="400"):
        client.get_feed_page(since=SINCE)

    assert len(nav.requests) == 1


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_temporary_errors_are_retried_then_succeed(
    nav: FakeNav, load_fixture: Callable[[str], Any], status: int
) -> None:
    nav.add(
        "/api/v1/feed",
        httpx.Response(status),
        httpx.Response(200, json=load_fixture("nav_feed.json")),
    )

    with nav.client() as client:
        page = client.get_feed_page(since=SINCE)

    assert page is not None
    assert len(nav.requests) == 2


def test_network_errors_are_retried_then_succeed(
    nav: FakeNav, load_fixture: Callable[[str], Any]
) -> None:
    nav.add(
        "/api/v1/feed",
        httpx.ConnectError("connection refused"),
        httpx.ReadTimeout("timed out"),
        httpx.Response(200, json=load_fixture("nav_feed.json")),
    )

    with nav.client() as client:
        page = client.get_feed_page(since=SINCE)

    assert page is not None
    assert len(nav.requests) == 3


def test_gives_up_after_max_attempts_on_server_errors(nav: FakeNav) -> None:
    nav.add("/api/v1/feed", httpx.Response(503))

    with (
        nav.client(max_attempts=3) as client,
        pytest.raises(NavApiError, match="503") as exc_info,
    ):
        client.get_feed_page(since=SINCE)

    assert len(nav.requests) == 3
    assert TOKEN not in str(exc_info.value)


def test_gives_up_after_max_attempts_on_network_errors(nav: FakeNav) -> None:
    nav.add("/api/v1/feed", httpx.ConnectError("connection refused"))

    with (
        nav.client(max_attempts=2) as client,
        pytest.raises(NavApiError, match="Could not reach"),
    ):
        client.get_feed_page(since=SINCE)

    assert len(nav.requests) == 2


def test_client_requires_a_token() -> None:
    with pytest.raises(ValueError, match="token"):
        NavClient("   ")


def test_token_is_not_exposed_in_client_repr() -> None:
    with NavClient(TOKEN) as client:
        assert TOKEN not in repr(client)
        assert TOKEN not in repr(vars(client) if hasattr(client, "__dict__") else "")


# --------------------------------------------------------------------------
# Public token
# --------------------------------------------------------------------------


def test_fetch_public_token_extracts_jwt() -> None:
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2lnbmF0dXJl"

    def handler(request: httpx.Request) -> httpx.Response:
        assert "Authorization" not in request.headers
        return httpx.Response(200, text=f"Current public token for Nav:\n{jwt}\n")

    assert fetch_public_token(transport=httpx.MockTransport(handler)) == jwt


def test_fetch_public_token_without_jwt_raises() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="nothing"))

    with pytest.raises(NavResponseError):
        fetch_public_token(transport=transport)


def test_fetch_public_token_http_error_raises() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(503))

    with pytest.raises(NavApiError):
        fetch_public_token(transport=transport)
