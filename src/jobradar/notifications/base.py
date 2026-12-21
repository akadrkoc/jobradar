"""Data for a job digest, independent of how it is delivered."""

from dataclasses import dataclass
from datetime import date

from jobradar.filters import Decision, FilterResult
from jobradar.models import JobPosting


class NotificationError(Exception):
    """The digest was not delivered; its jobs must not be marked as sent."""


@dataclass(frozen=True, slots=True)
class DigestJob:
    """One job in the digest with its filter result and score."""

    job: JobPosting
    result: FilterResult
    score: int
    is_update: bool = False


@dataclass(frozen=True, slots=True)
class Digest:
    """Everything shown in one digest."""

    day: date
    jobs_processed: int
    jobs: tuple[DigestJob, ...]

    @property
    def matches(self) -> list[DigestJob]:
        """Clear matches, best score first."""
        return self._ranked(Decision.MATCH)

    @property
    def reviews(self) -> list[DigestJob]:
        """Uncertain jobs for a manual check, best score first."""
        return self._ranked(Decision.REVIEW)

    def _ranked(self, decision: Decision) -> list[DigestJob]:
        jobs = [item for item in self.jobs if item.result.decision is decision]
        return sorted(jobs, key=lambda item: item.score, reverse=True)
