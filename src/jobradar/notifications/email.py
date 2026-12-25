"""Render the digest as an email and send it over an encrypted connection.

Text from job ads is untrusted input. Everything is escaped before it goes
into HTML, and ad descriptions are left out because they may contain personal
data such as the name or phone number of a contact person.
"""

import smtplib
import ssl
from datetime import UTC, date, datetime
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, make_msgid, parseaddr
from html import escape

from jobradar.config import SmtpSettings
from jobradar.filters import Decision
from jobradar.models import JobPosting
from jobradar.notifications.base import Digest, DigestJob, NotificationError
from jobradar.scoring import MAX_SCORE

IMPLICIT_TLS_PORT = 465
TIMEOUT_SECONDS = 30

# Email clients ignore most modern CSS, so styles are simple and inline.
_BODY = "font-family:Arial,sans-serif;color:#1f2933;max-width:640px;margin:0 auto"
_CARD = "border:1px solid #d9e2ec;border-radius:8px;padding:16px;margin:0 0 12px"
_MUTED = "color:#52606d;font-size:14px;margin:4px 0"


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------


def render_subject(digest: Digest) -> str:
    """Subject line. Holds only numbers and a date, never text from an ad."""
    matches, reviews = len(digest.matches), len(digest.reviews)
    return (
        f"JobRadar {format_day(digest.day)}: "
        f"{_count(matches, 'new match', 'new matches')}, {reviews} to review"
    )


def render_text(digest: Digest) -> str:
    """Plain-text version, for clients that do not show HTML."""
    lines = [render_subject(digest), f"Jobs processed: {digest.jobs_processed}"]
    if not digest.matches and not digest.reviews:
        lines += ["", "No new relevant jobs."]
    for heading, items in _sections(digest):
        lines += ["", heading.upper()]
        for item in items:
            lines += ["", f"[{item.score}/{MAX_SCORE}] {_title(item)}"]
            lines += [f"  {label}: {value}" for label, value in _details(item)]
            lines.append(f"  Apply: {_apply_url(item.job)}")
    return "\n".join(lines) + "\n"


def render_html(digest: Digest) -> str:
    """HTML version of the digest."""
    parts = [
        "<h1 style='font-size:22px'>JobRadar</h1>",
        f"<p style='{_MUTED}'>{format_day(digest.day)} &middot; "
        f"{_count(digest.jobs_processed, 'job', 'jobs')} processed &middot; "
        f"{_count(len(digest.matches), 'new match', 'new matches')}</p>",
    ]
    if not digest.matches and not digest.reviews:
        parts.append("<p>No new relevant jobs.</p>")
    for heading, items in _sections(digest):
        parts.append(f"<h2 style='font-size:18px'>{escape(heading)}</h2>")
        parts += [_render_card(item) for item in items]
    content = "\n".join(parts)
    return (
        "<!DOCTYPE html>\n<html lang='en'><head><meta charset='utf-8'></head>\n"
        f"<body style='{_BODY}'>\n{content}\n</body></html>\n"
    )


def _render_card(item: DigestJob) -> str:
    details = "\n".join(
        f"<p style='{_MUTED}'><strong>{escape(label)}:</strong> {escape(value)}</p>"
        for label, value in _details(item)
    )
    return (
        f"<div style='{_CARD}'>\n"
        f"<h3 style='font-size:16px;margin:0 0 8px'>{escape(_title(item))} "
        f"<span style='color:#0b6e4f'>{item.score}/{MAX_SCORE}</span></h3>\n"
        f"{details}\n"
        f"<p style='margin:12px 0 0'><a href='{escape(_apply_url(item.job))}'>Apply</a>"
        f" &middot; <a href='{escape(item.job.url)}'>View ad</a></p>\n</div>"
    )


def _sections(digest: Digest) -> list[tuple[str, list[DigestJob]]]:
    sections = [("Matches", digest.matches), ("Check manually", digest.reviews)]
    return [(heading, items) for heading, items in sections if items]


def _title(item: DigestJob) -> str:
    return f"{item.job.title} (updated)" if item.is_update else item.job.title


def _details(item: DigestJob) -> list[tuple[str, str]]:
    """Label/value pairs shared by the text and HTML versions (unescaped)."""
    job, result = item.job, item.result
    deadline = format_day(job.deadline) if job.deadline else job.deadline_text
    details = [
        ("Company", job.company or "Unknown"),
        ("Location", format_place(job.location) or "Unknown"),
        ("Deadline", deadline or "Unknown"),
        ("Keywords", ", ".join(result.matched_keywords) or "None"),
    ]
    if result.decision is Decision.REVIEW:
        details.append(("Why review", " ".join(result.reasons)))
    if result.notes:
        # The sentence behind a note comes from the description: leave it out.
        notes = dict.fromkeys(f"{n.label} ({n.requirement})" for n in result.notes)
        details.append(("Notes", ", ".join(notes)))
    return details


def _apply_url(job: JobPosting) -> str:
    # NAV's terms: the apply link must lead directly to the original form.
    return job.application_url or job.url


def format_day(day: date) -> str:
    """Norwegian date format, e.g. ``15.01.2027``."""
    return f"{day:%d.%m.%Y}"


def format_place(place: str) -> str:
    """NAV sends places in capitals: ``"MO I RANA"`` becomes ``"Mo i Rana"``."""
    return place.title().replace(" I ", " i ") if place.isupper() else place


def _count(number: int, singular: str, plural: str) -> str:
    return f"{number} {singular if number == 1 else plural}"


# --------------------------------------------------------------------------
# Sending
# --------------------------------------------------------------------------


SENDER_NAME = "JobRadar"


def build_message(digest: Digest, settings: SmtpSettings) -> EmailMessage:
    """Create a message with a plain-text part and an HTML alternative."""
    message = EmailMessage()
    message["Subject"] = render_subject(digest)
    # The display name makes the digest easy to spot in the inbox.
    message["From"] = formataddr((SENDER_NAME, settings.sender))
    message["To"] = ", ".join(settings.recipients)
    message["Date"] = format_datetime(datetime.now(UTC))
    # Without a domain, make_msgid() would reveal this computer's hostname.
    domain = parseaddr(settings.sender)[1].rpartition("@")[2]
    message["Message-ID"] = make_msgid(domain=domain)
    message.set_content(render_text(digest))
    message.add_alternative(render_html(digest), subtype="html")
    return message


def send_message(message: EmailMessage, settings: SmtpSettings) -> None:
    """Send ``message``. Returning normally means the server accepted it.

    Port 465 uses TLS from the start; every other port must upgrade with
    STARTTLS before logging in. There is no unencrypted fallback.

    Raises:
        NotificationError: If the message was not accepted for all recipients.
    """
    context = ssl.create_default_context()  # verifies certificate and hostname
    try:
        if settings.port == IMPLICIT_TLS_PORT:
            smtp: smtplib.SMTP = smtplib.SMTP_SSL(
                settings.host, settings.port, timeout=TIMEOUT_SECONDS, context=context
            )
        else:
            smtp = smtplib.SMTP(settings.host, settings.port, timeout=TIMEOUT_SECONDS)
        with smtp:
            if settings.port != IMPLICIT_TLS_PORT:
                smtp.starttls(context=context)
            smtp.login(settings.username, settings.password)
            refused = smtp.send_message(message)
    except smtplib.SMTPAuthenticationError as exc:
        raise NotificationError(
            "The SMTP server rejected the login. Check SMTP_USERNAME and "
            "SMTP_PASSWORD (Gmail needs an app password)."
        ) from exc
    except (smtplib.SMTPException, OSError) as exc:
        # Only the error type: server replies can repeat addresses.
        raise NotificationError(
            f"Could not send email via {settings.host}:{settings.port} "
            f"({type(exc).__name__})."
        ) from exc
    if refused:
        raise NotificationError(f"The server refused {len(refused)} recipient(s).")
