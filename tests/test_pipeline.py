"""End-to-end tests: a fake NAV feed, a real SQLite database, a fake mailbox."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from tenacity import wait_none

from jobradar.config import AppConfig, load_config
from jobradar.models import JobStatus
from jobradar.notifications.base import Digest, NotificationError
from jobradar.pipeline import RunResult, run
from jobradar.sources.nav import NavApiError, NavClient
from jobradar.storage import Storage

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config"
DAY_1 = datetime(2026, 12, 21, 7, 0, tzinfo=UTC)
PAGE_SIZE = 3


class FakeNav:
    """An append-only feed with small pages, like NAV's but in memory."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.entries: dict[str, dict[str, Any]] = {}
        self.requested_entries: list[str] = []
        self.broken_entries: dict[str, httpx.Response] = {}
        self.clock = DAY_1 - timedelta(hours=1)

    def publish(self, name: str, status: str = "ACTIVE", **content: Any) -> None:
        """Add a change to the feed: a new, edited or closed ad."""
        self.clock += timedelta(minutes=1)
        entry_id = entry_id_of(name)
        time = self.clock.isoformat()
        self.items.append(
            {
                "id": entry_id,
                "date_modified": time,
                "_feed_entry": {"status": status, "title": name, "municipal": "OSLO"},
            }
        )
        entry: dict[str, Any] = {"uuid": entry_id, "status": status, "sistEndret": time}
        if status == "ACTIVE":
            entry["ad_content"] = {
                "title": name,
                "description": "<p>Java og SQL.</p>",
                "employer": {"name": "Fjordkode AS"},
                "workLocations": [{"city": "OSLO", "municipal": "OSLO"}],
                "applicationDue": "2027-01-15",
                **content,
            }
        self.entries[entry_id] = entry

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        last = path.rsplit("/", 1)[-1]
        if "feedentry" in path:
            self.requested_entries.append(last)
            if last in self.broken_entries:
                return self.broken_entries[last]
            return httpx.Response(200, json=self.entries[last])
        number = 0 if last == "feed" else int(last)
        items = self.items[number * PAGE_SIZE : (number + 1) * PAGE_SIZE]
        etag = f"{number}-{len(items)}"
        if request.headers.get("If-None-Match") == etag:
            return httpx.Response(304)
        has_next = len(self.items) > (number + 1) * PAGE_SIZE
        page = {
            "id": str(number),
            "feed_url": f"/api/v1/feed/{number}",
            "next_url": f"/api/v1/feed/{number + 1}" if has_next else None,
            "items": items,
        }
        return httpx.Response(200, json=page, headers={"ETag": etag})


def entry_id_of(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, name))


class World:
    """The fake outside world plus a helper that performs one daily run."""

    def __init__(self, storage: Storage, config: AppConfig) -> None:
        self.nav = FakeNav()
        self.storage = storage
        self.config = config
        self.inbox: list[Digest] = []

    def run(self, day: int = 1, dry_run: bool = False, send: Any = None) -> RunResult:
        now = DAY_1 + timedelta(days=day - 1)
        with NavClient(
            "token",
            transport=httpx.MockTransport(self.nav.handle),
            max_attempts=2,
            retry_wait=wait_none(),
        ) as client:
            return run(
                client,
                self.storage,
                self.config,
                now=now,
                today=now.date(),
                send=None if dry_run else (send or self.inbox.append),
            )

    def received(self) -> list[list[str]]:
        return [[item.job.title for item in digest.jobs] for digest in self.inbox]


@pytest.fixture
def world() -> Iterator[World]:
    config = load_config(REPO_CONFIG, REPO_CONFIG / "profile.example.yaml")
    with Storage(":memory:") as storage:
        yield World(storage, config)


# ---- The normal day -------------------------------------------------------


def test_relevant_jobs_are_stored_and_sent(world: World) -> None:
    world.nav.publish("Junior utvikler")
    world.nav.publish("Sykepleier", description="Turnus.")
    world.nav.publish("Systemutvikler")
    world.nav.publish("Senior utvikler")

    result = world.run()

    assert world.received() == [["Junior utvikler", "Systemutvikler"]]
    assert result.sent
    assert (result.sync.ads_processed, result.sync.new) == (4, 2)
    # Irrelevant ads are not kept.
    assert world.storage.count_jobs()[JobStatus.ACTIVE] == 2


def test_second_run_without_changes_sends_nothing(world: World) -> None:
    world.nav.publish("Junior utvikler")
    world.run(day=1)
    world.nav.requested_entries.clear()

    result = world.run(day=2)

    assert not result.sent
    assert len(world.inbox) == 1
    assert world.nav.requested_entries == []


def test_next_run_reads_only_what_is_new(world: World) -> None:
    for name in ("Sykepleier", "Kokk", "Junior utvikler", "Frisør", "Lærer"):
        world.nav.publish(name)
    world.run(day=1)
    world.nav.requested_entries.clear()

    world.nav.publish("Junior systemutvikler")
    world.nav.publish("Graduate utvikler")
    world.nav.publish("Trainee utvikler")
    world.run(day=2)

    assert world.received()[1] == [
        "Junior systemutvikler",
        "Graduate utvikler",
        "Trainee utvikler",
    ]
    # Frisør and Lærer are on the page that is read again. Only Lærer, the
    # newest item of day 1, is checked once more.
    requested = world.nav.requested_entries
    assert entry_id_of("Frisør") not in requested
    assert len(requested) == 4


# ---- Changes over time ----------------------------------------------------


def test_edited_job_is_sent_again_as_an_update(world: World) -> None:
    world.nav.publish("Junior utvikler")
    world.run(day=1)
    world.nav.publish("Junior utvikler", applicationDue="2027-02-01")

    result = world.run(day=2)

    assert result.sync.updated == 1
    assert world.inbox[1].jobs[0].is_update


def test_closed_job_is_never_sent(world: World) -> None:
    world.nav.publish("Junior utvikler")
    world.run(day=1, dry_run=True)
    world.nav.publish("Junior utvikler", status="INACTIVE")

    result = world.run(day=2)

    assert result.sync.deactivated == 1
    assert world.inbox == []


def test_job_opened_and_closed_in_the_same_sync_is_ignored(world: World) -> None:
    world.nav.publish("Junior utvikler")
    world.nav.publish("Junior utvikler", status="INACTIVE")

    world.run()

    assert world.inbox == []
    assert world.nav.requested_entries == []


def test_job_closed_between_feed_and_details_is_ignored(world: World) -> None:
    world.nav.publish("Junior utvikler")
    world.nav.broken_entries[entry_id_of("Junior utvikler")] = httpx.Response(404)

    result = world.run()

    assert world.inbox == []
    assert result.sync.skipped == 0


def test_stored_job_that_becomes_irrelevant_is_updated_but_not_sent(
    world: World,
) -> None:
    world.nav.publish("Junior utvikler")
    world.run(day=1)
    world.nav.publish("Junior utvikler", workLocations=[{"city": "BERGEN"}])

    result = world.run(day=2)

    assert result.sync.updated == 1
    assert len(world.inbox) == 1


def test_unsent_job_is_dropped_when_its_deadline_passes(world: World) -> None:
    world.nav.publish("Junior utvikler", applicationDue="2026-12-22")
    world.run(day=1, dry_run=True)

    world.run(day=3)

    assert world.inbox == []


# ---- When something fails -------------------------------------------------


def test_dry_run_sends_nothing_and_keeps_jobs_for_the_real_run(world: World) -> None:
    world.nav.publish("Junior utvikler")

    preview = world.run(dry_run=True)
    world.run()

    assert not preview.sent
    assert len(preview.digest.jobs) == 1
    assert world.received() == [["Junior utvikler"]]


def test_failed_email_is_retried_on_the_next_run(world: World) -> None:
    def fail(digest: Digest) -> None:
        raise NotificationError("mail server is down")

    world.nav.publish("Junior utvikler")
    with pytest.raises(NotificationError):
        world.run(day=1, send=fail)

    world.run(day=2)

    assert world.received() == [["Junior utvikler"]]


def test_nav_failure_writes_nothing_and_loses_nothing(world: World) -> None:
    world.nav.publish("Junior utvikler")
    world.nav.publish("Junior systemutvikler")
    broken = world.nav.broken_entries
    broken[entry_id_of("Junior systemutvikler")] = httpx.Response(503)

    with pytest.raises(NavApiError):
        world.run()
    assert world.storage.count_jobs()[JobStatus.ACTIVE] == 0
    assert world.storage.load_sync_state("nav") is None

    broken.clear()
    world.run()
    assert world.received() == [["Junior utvikler", "Junior systemutvikler"]]


@pytest.mark.parametrize(
    "response",
    [httpx.Response(200, text="not json"), httpx.Response(200, json={"uuid": "x"})],
)
def test_one_malformed_ad_does_not_stop_the_run(
    world: World, response: httpx.Response
) -> None:
    world.nav.publish("Broken utvikler")
    world.nav.publish("Junior utvikler")
    world.nav.broken_entries[entry_id_of("Broken utvikler")] = response

    result = world.run()

    assert result.sync.skipped == 1
    assert world.received() == [["Junior utvikler"]]


def test_crash_while_saving_rolls_back_jobs_and_position(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.nav.publish("Junior utvikler")

    def crash(*args: object, **kwargs: object) -> None:
        raise RuntimeError("power cut")

    with monkeypatch.context() as patch:
        patch.setattr(world.storage, "save_sync_state", crash)
        with pytest.raises(RuntimeError):
            world.run()
    assert world.storage.count_jobs()[JobStatus.ACTIVE] == 0

    world.run()
    assert world.received() == [["Junior utvikler"]]


def test_old_closed_jobs_are_cleaned_up(world: World) -> None:
    world.nav.publish("Junior utvikler")
    world.run(day=1)
    world.nav.publish("Junior utvikler", status="INACTIVE")
    world.run(day=2)
    assert world.storage.count_jobs()[JobStatus.INACTIVE] == 1

    world.run(day=100)

    assert world.storage.count_jobs()[JobStatus.INACTIVE] == 0
