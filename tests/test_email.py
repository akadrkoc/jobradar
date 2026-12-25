"""Tests for the email digest. SMTP is always replaced by a fake server."""

import smtplib
import ssl
from datetime import date
from typing import Any

import pytest

from jobradar.config import SmtpSettings
from jobradar.filters import Decision, EligibilityNote, FilterResult, Requirement
from jobradar.models import JobLocation, JobPosting, JobSource, JobStatus
from jobradar.notifications import email
from jobradar.notifications.base import Digest, DigestJob, NotificationError

DAY = date(2026, 12, 21)
PASSWORD = "secret-app-password"


def make_item(
    title: str = "Junior utvikler",
    score: int = 50,
    decision: Decision = Decision.MATCH,
    notes: tuple[EligibilityNote, ...] = (),
    is_update: bool = False,
    **job: Any,
) -> DigestJob:
    data: dict[str, Any] = {
        "source": JobSource.NAV,
        "external_id": title,
        "title": title,
        "company": "Fjordkode AS",
        "locations": (JobLocation(city="BÆRUM"),),
        "url": "https://example.com/ad",
        "application_url": "https://example.com/apply?a=1&b=2",
        "deadline": date(2027, 1, 15),
        "status": JobStatus.ACTIVE,
    }
    result = FilterResult(decision, ("The reason.",), ("junior", "java"), notes)
    return DigestJob(JobPosting(**(data | job)), result, score, is_update)


def make_digest(*items: DigestJob) -> Digest:
    return Digest(day=DAY, jobs_processed=123, jobs=items)


def make_settings(port: int = 587) -> SmtpSettings:
    return SmtpSettings(
        host="smtp.example.com",
        port=port,
        username="user",
        password=PASSWORD,
        sender="radar@example.com",
        recipients=("me@example.com", "you@example.com"),
    )


# ---- Rendering ------------------------------------------------------------


@pytest.mark.parametrize("render", [email.render_text, email.render_html])
def test_digest_contains_all_job_details(render: Any) -> None:
    output = render(make_digest(make_item()))

    for expected in (
        "21.12.2026",
        "123",
        "1 new match",
        "Junior utvikler",
        "Fjordkode AS",
        "Bærum",
        "50/100",
        "15.01.2027",
        "junior, java",
    ):
        assert expected in output


def test_jobs_are_sorted_by_score_and_matches_come_first() -> None:
    text = email.render_text(
        make_digest(
            make_item("Review 90", 90, Decision.REVIEW),
            make_item("Match 20", 20),
            make_item("Match 70", 70),
            make_item("Rejected", 99, Decision.REJECT),
        )
    )

    positions = [text.index(t) for t in ("Match 70", "Match 20", "Review 90")]
    assert positions == sorted(positions)
    assert "Rejected" not in text


def test_untrusted_text_is_escaped_in_html() -> None:
    evil = "<script>alert('x')</script>"
    html = email.render_html(
        make_digest(
            make_item(
                evil,
                company=evil,
                locations=(JobLocation(city=evil),),
                deadline=None,
                deadline_text=evil,
                url="https://example.com/'onclick='alert(1)",
            )
        )
    )

    assert "<script" not in html
    assert "&lt;script&gt;" in html
    assert "'onclick='" not in html
    assert "apply?a=1&amp;b=2" in html


def test_description_and_quoted_sentences_are_left_out() -> None:
    note = EligibilityNote(
        "clearance", "Security clearance", Requirement.REQUIRED, "ring kari på 99999999"
    )
    digest = make_digest(make_item(description="Ring Kari på 99999999", notes=(note,)))

    for output in (email.render_text(digest), email.render_html(digest)):
        assert "99999999" not in output
        assert "Security clearance (required)" in output


def test_apply_link_falls_back_to_the_ad() -> None:
    text = email.render_text(make_digest(make_item(application_url=None)))

    assert "Apply: https://example.com/ad" in text


def test_missing_details_are_shown_as_unknown() -> None:
    text = email.render_text(
        make_digest(make_item(company=None, locations=(), deadline=None))
    )

    assert text.count("Unknown") == 3


def test_updates_and_review_reasons_are_shown() -> None:
    text = email.render_text(
        make_digest(make_item(decision=Decision.REVIEW, is_update=True))
    )

    assert "Junior utvikler (updated)" in text
    assert "Why review: The reason." in text


def test_empty_digest() -> None:
    assert "No new relevant jobs." in email.render_text(make_digest())
    assert "No new relevant jobs." in email.render_html(make_digest())


@pytest.mark.parametrize(
    ("place", "expected"),
    [("OSLO", "Oslo"), ("MO I RANA", "Mo i Rana"), ("Ski", "Ski"), ("", "")],
)
def test_format_place(place: str, expected: str) -> None:
    assert email.format_place(place) == expected


def test_message_has_headers_and_both_versions() -> None:
    message = email.build_message(make_digest(make_item()), make_settings())

    assert message["From"] == "JobRadar <radar@example.com>"
    assert message["To"] == "me@example.com, you@example.com"
    assert message["Message-ID"].endswith("@example.com>")
    types = [part.get_content_type() for part in message.iter_parts()]
    assert types == ["text/plain", "text/html"]
    assert "Bærum" in message.get_body(("plain",)).get_content()


# ---- Sending --------------------------------------------------------------


class FakeServer:
    """Records the SMTP conversation; ``errors`` makes a step fail."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.contexts: list[ssl.SSLContext] = []
        self.errors: dict[str, Exception] = {}
        self.refused: dict[str, tuple[int, bytes]] = {}

    def step(self, name: str) -> None:
        self.calls.append(name)
        if name in self.errors:
            raise self.errors[name]


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> FakeServer:
    fake = FakeServer()

    class FakeSmtp:
        connect_step = "connect"

        def __init__(self, host: str, port: int, **options: Any) -> None:
            if "context" in options:
                fake.contexts.append(options["context"])
            fake.step(self.connect_step)

        def __enter__(self) -> "FakeSmtp":
            return self

        def __exit__(self, *args: object) -> None:
            fake.calls.append("close")

        def starttls(self, *, context: ssl.SSLContext) -> None:
            fake.contexts.append(context)
            fake.step("starttls")

        def login(self, username: str, password: str) -> None:
            fake.step("login")

        def send_message(self, message: object) -> dict[str, tuple[int, bytes]]:
            fake.step("send")
            return fake.refused

    class FakeSmtpSsl(FakeSmtp):
        connect_step = "connect-tls"

    monkeypatch.setattr(smtplib, "SMTP", FakeSmtp)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSmtpSsl)
    return fake


def send(port: int = 587) -> None:
    settings = make_settings(port)
    email.send_message(email.build_message(make_digest(), settings), settings)


@pytest.mark.parametrize(
    ("port", "conversation"),
    [
        (587, ["connect", "starttls", "login", "send", "close"]),
        (465, ["connect-tls", "login", "send", "close"]),
    ],
)
def test_connection_is_encrypted_before_login(
    server: FakeServer, port: int, conversation: list[str]
) -> None:
    send(port)

    assert server.calls == conversation
    context = server.contexts[0]
    assert context.verify_mode is ssl.CERT_REQUIRED
    assert context.check_hostname


def test_no_login_when_the_server_does_not_support_tls(server: FakeServer) -> None:
    server.errors["starttls"] = smtplib.SMTPNotSupportedError("no STARTTLS")

    with pytest.raises(NotificationError):
        send()

    assert "login" not in server.calls


@pytest.mark.parametrize(
    ("step", "error", "message"),
    [
        ("connect", ConnectionRefusedError("refused"), "Could not send"),
        ("connect", TimeoutError("slow"), "Could not send"),
        ("starttls", ssl.SSLCertVerificationError("bad cert"), "Could not send"),
        (
            "login",
            smtplib.SMTPAuthenticationError(535, PASSWORD.encode()),
            "rejected the login",
        ),
        ("send", smtplib.SMTPServerDisconnected("gone"), "Could not send"),
    ],
)
def test_failures_become_notification_errors_without_secrets(
    server: FakeServer, step: str, error: Exception, message: str
) -> None:
    server.errors[step] = error

    with pytest.raises(NotificationError, match=message) as exc_info:
        send()

    assert PASSWORD not in str(exc_info.value)


def test_refused_recipient_is_a_failure(server: FakeServer) -> None:
    server.refused = {"you@example.com": (550, b"unknown")}

    with pytest.raises(NotificationError, match="refused 1"):
        send()


def test_envelope_sender_is_the_bare_address(monkeypatch: pytest.MonkeyPatch) -> None:
    # The real smtplib reads the envelope addresses from the headers; the
    # display name must not end up in the SMTP "MAIL FROM" command.
    envelope: list[object] = []
    connection = smtplib.SMTP()  # no host given, so nothing is connected
    monkeypatch.setattr(connection, "ehlo_or_helo_if_needed", lambda: None)
    monkeypatch.setattr(
        connection, "sendmail", lambda *args, **kwargs: envelope.extend(args[:2])
    )

    connection.send_message(email.build_message(make_digest(), make_settings()))

    assert envelope[0] == "radar@example.com"
