"""Decide whether a job posting is relevant for the user.

Every job gets one of three decisions, always with human-readable reasons:

- ``MATCH``:  relevant and suitable for a junior; goes into the digest.
- ``REVIEW``: relevant, but something is uncertain (e.g. security clearance
  or no junior signal). Shown separately for a manual check.
- ``REJECT``: not relevant (wrong location, not a software job, senior...).

The rules, in order:

1. Inactive jobs and jobs whose deadline has passed are rejected.
2. The job must be in a preferred location, or be fully remote.
3. It must be a software job: a software keyword in the title, or several
   different ones in the description.
4. A senior title ("Senior utvikler") is rejected unless the title is also
   junior ("Junior/Senior utvikler").
5. If the job *requires* more years of experience than allowed, it is rejected
   (or reviewed when it also has a junior signal). Years that are only
   "preferred" just add a note.
6. Senior words in the description never reject a job with a junior signal:
   "you will work with senior colleagues" is fine.
7. Eligibility rules (clearance, language, degree...) add notes or send the
   job to review, depending on whether the sentence is a requirement.
8. A job without any junior signal is sent to review (or rejected when
   ``require_junior_signal`` is set).
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from jobradar.config import Action, FilterConfig
from jobradar.models import JobPosting

# "3 års erfaring", "minst 3 år med relevant erfaring", "2-4 years of experience",
# "5+ years of professional experience". The lower bound of a range is used.
_EXPERIENCE = re.compile(
    r"(\d{1,2})\s*(?:-\s*\d{1,2}\s*)?\+?\s*(?:års?|years?|yrs?)"
    r"(?:\s+[\w-]+){0,3}?\s+(?:arbeidserfaring|erfaring|experience)\b"
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")


class Decision(StrEnum):
    MATCH = "match"
    REVIEW = "review"
    REJECT = "reject"


class Requirement(StrEnum):
    """How strongly a sentence asks for something."""

    REQUIRED = "required"
    PREFERRED = "preferred"
    UNCLEAR = "unclear"


@dataclass(frozen=True, slots=True)
class EligibilityNote:
    """Something the user should know before applying."""

    rule_id: str
    label: str
    requirement: Requirement
    sentence: str


@dataclass(frozen=True, slots=True)
class FilterResult:
    decision: Decision
    reasons: tuple[str, ...]
    matched_keywords: tuple[str, ...]
    notes: tuple[EligibilityNote, ...] = ()
    is_remote: bool = False

    @property
    def is_relevant(self) -> bool:
        """``True`` for MATCH and REVIEW: the user should see the job."""
        return self.decision is not Decision.REJECT


def normalize_text(text: str) -> str:
    """Lower-case text and unify dashes and whitespace for matching."""
    text = text.casefold().replace("\u2013", "-").replace("\u2014", "-")
    return re.sub(r"[ \t\u00a0]+", " ", text)


class KeywordMatcher:
    """Finds whole-word keywords in text. Patterns are compiled once.

    A keyword ending in ``*`` matches as a prefix (``senior*`` matches
    ``seniorrådgiver``).
    """

    def __init__(self, keywords: Iterable[str]) -> None:
        self._patterns = [(kw, _keyword_pattern(kw)) for kw in dict.fromkeys(keywords)]

    def find(self, text: str) -> list[str]:
        """Return the keywords present in ``text``, in configuration order."""
        return [
            kw.rstrip("*") for kw, pattern in self._patterns if pattern.search(text)
        ]

    def any(self, text: str) -> bool:
        return any(pattern.search(text) for _, pattern in self._patterns)

    def remove(self, text: str) -> str:
        """Return ``text`` with every keyword blanked out."""
        for _, pattern in self._patterns:
            text = pattern.sub(" ", text)
        return text


def _keyword_pattern(keyword: str) -> re.Pattern[str]:
    # A trailing "*" makes the keyword a prefix: "senior*" also matches the
    # Norwegian compound "seniorrådgiver".
    is_prefix = keyword.endswith("*")
    keyword = keyword.rstrip("*")
    body = r"\s+".join(re.escape(part) for part in normalize_text(keyword).split())
    # Only demand a word boundary where the keyword itself starts or ends with
    # a word character, so ".net" also matches inside "asp.net".
    left = r"(?<!\w)" if re.match(r"\w", keyword) else ""
    right = r"(?!\w)" if re.search(r"\w$", keyword) and not is_prefix else ""
    return re.compile(left + body + right)


class JobFilter:
    """Applies the filter rules from a :class:`FilterConfig`.

    Build it once and reuse it for all jobs; building compiles the patterns.
    """

    def __init__(self, config: FilterConfig) -> None:
        self._config = config
        self._junior = KeywordMatcher(config.junior_keywords)
        self._software = KeywordMatcher(config.software_keywords)
        self._software_ignore = KeywordMatcher(config.software_ignore_phrases)
        self._senior = KeywordMatcher(config.senior_keywords)
        self._remote = KeywordMatcher(config.remote_patterns)
        self._mandatory = KeywordMatcher(config.mandatory_markers)
        self._preferred = KeywordMatcher(config.preferred_markers)
        self._rules = [
            (rule, KeywordMatcher(rule.patterns)) for rule in config.eligibility_rules
        ]
        self._locations = {loc.casefold() for loc in config.preferred_locations}
        self._aliases = {
            alias.casefold(): name.casefold()
            for alias, name in config.location_aliases.items()
        }

    def evaluate(self, job: JobPosting, *, today: date) -> FilterResult:
        """Decide whether ``job`` is relevant. ``today`` is passed in so that
        results are reproducible (and testable)."""
        title = normalize_text(job.title)
        description = normalize_text(job.description)
        full_text = f"{title}\n{description}"

        junior_hits = self._junior.find(full_text)
        software_title = self._find_software(title)
        software_text = self._find_software(full_text)
        matched = tuple(dict.fromkeys(junior_hits + software_text))
        is_remote = self._config.accept_remote and self._remote.any(full_text)

        def result(decision: Decision, *reasons: str) -> FilterResult:
            return FilterResult(decision, reasons, matched, tuple(notes), is_remote)

        notes: list[EligibilityNote] = []

        # 1. Status and deadline
        if not job.is_active:
            return result(Decision.REJECT, "The job is no longer active.")
        if job.deadline is not None and job.deadline < today:
            return result(Decision.REJECT, f"The deadline ({job.deadline}) has passed.")

        # 2. Location
        review: list[str] = []
        if not is_remote:
            if not job.locations:
                review.append("The job has no location.")
            elif not self._in_preferred_location(job):
                return result(
                    Decision.REJECT,
                    f"Location ({job.location}) is not a preferred location.",
                )

        # 3. Software relevance
        description_hits = self._find_software(description)
        if not software_title and (
            len(description_hits) < self._config.software_description_min_matches
        ):
            return result(Decision.REJECT, "Not a software job.")

        # 4. Senior title
        junior_title = self._junior.any(title)
        senior_title = self._senior.find(title)
        if senior_title and not junior_title:
            return result(
                Decision.REJECT,
                f"Senior title ({', '.join(senior_title)}).",
            )

        has_junior_signal = bool(junior_hits)
        sentences = _sentences(description)

        # 5. Required years of experience
        for years, sentence in self._experience_requirements(sentences):
            if years <= self._config.max_required_years:
                continue
            requirement = self._requirement(sentence)
            label = f"{years}+ years of experience"
            notes.append(EligibilityNote("experience", label, requirement, sentence))
            if requirement is Requirement.PREFERRED:
                continue
            if not has_junior_signal:
                return result(Decision.REJECT, f"Requires {label}.")
            review.append(f"Junior signal, but asks for {label}.")

        # 6. Senior words in the description (only matter without junior signal)
        senior_text = self._senior.find(description)
        if senior_text and not has_junior_signal:
            review.append(f"Mentions {', '.join(senior_text)} and no junior signal.")

        # 7. Eligibility rules
        for rule, matcher in self._rules:
            sentence = next((s for s in sentences if matcher.any(s)), None)
            if sentence is None:
                continue
            requirement = self._requirement(sentence)
            notes.append(EligibilityNote(rule.id, rule.label, requirement, sentence))
            action = _action_for(
                rule.when_required, rule.when_unclear, rule.when_preferred, requirement
            )
            if action == "reject":
                return result(Decision.REJECT, f"{rule.label} ({requirement}).")
            if action == "review":
                review.append(f"{rule.label} ({requirement}).")

        # 8. Junior signal
        if not has_junior_signal:
            if self._config.require_junior_signal:
                return result(Decision.REJECT, "No junior or graduate signal.")
            review.append("No junior or graduate signal.")

        if review:
            return result(Decision.REVIEW, *review)
        return result(Decision.MATCH, f"Junior signal: {', '.join(junior_hits)}.")

    def _find_software(self, text: str) -> list[str]:
        return self._software.find(self._software_ignore.remove(text))

    def _in_preferred_location(self, job: JobPosting) -> bool:
        for location in job.locations:
            for name in (location.city, location.municipality):
                if not name:
                    continue
                key = name.casefold()
                if self._aliases.get(key, key) in self._locations:
                    return True
        return False

    def _requirement(self, sentence: str) -> Requirement:
        # A preference word wins: "minst 3 år er en fordel" is a wish.
        if self._preferred.any(sentence):
            return Requirement.PREFERRED
        if self._mandatory.any(sentence):
            return Requirement.REQUIRED
        return Requirement.UNCLEAR

    @staticmethod
    def _experience_requirements(sentences: list[str]) -> list[tuple[int, str]]:
        found = []
        for sentence in sentences:
            for match in _EXPERIENCE.finditer(sentence):
                found.append((int(match.group(1)), sentence))
        return found


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_END.split(text) if part.strip()]


def _action_for(
    when_required: Action,
    when_unclear: Action,
    when_preferred: Action,
    requirement: Requirement,
) -> Action:
    if requirement is Requirement.REQUIRED:
        return when_required
    if requirement is Requirement.PREFERRED:
        return when_preferred
    return when_unclear
