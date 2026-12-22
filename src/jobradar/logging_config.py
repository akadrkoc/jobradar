"""Structured logging: events with key=value details, written to stderr.

Logs go to stderr so that stdout only contains the command's own output.
"""

import logging
import sys

import structlog


def configure_logging(level: int = logging.INFO) -> None:
    """Set up structlog. Call once, at the start of a command."""
    # Libraries (e.g. Tenacity's retry warnings) use the standard module.
    # httpx logs every request at INFO, so only its warnings are kept.
    logging.basicConfig(
        level=logging.WARNING, format="%(message)s", stream=sys.stderr, force=True
    )
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.KeyValueRenderer(
                key_order=["timestamp", "level", "event"]
            ),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
    )
