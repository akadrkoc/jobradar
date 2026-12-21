"""Rank relevant jobs: the higher the score, the better the fit.

The filter decides *whether* a job is shown; the score decides the *order*.
"""

from functools import lru_cache

from jobradar.config import ScoringConfig, ScoringWeights
from jobradar.filters import KeywordMatcher, normalize_text
from jobradar.models import JobPosting

MIN_SCORE = 0
MAX_SCORE = 100


def score_job(job: JobPosting, config: ScoringConfig) -> int:
    """Return how well ``job`` fits the user, from 0 (poor) to 100 (great).

    The function is pure: the same input always gives the same score, and it
    uses no clock, network or database. All point values come from
    ``config.weights``.

    Expected behaviour:

    - A junior signal in the title is worth more than one that only appears in
      the description. Several junior words do not add up.
    - Each *different* technology from the profile adds points, up to a
      maximum. Repeating a technology adds nothing.
    - The user's graduation year adds points, but only together with a junior
      signal; otherwise it is probably just a deadline or start date.
    - Senior words lower the score only if the job has no junior signal.
    - Matching ignores case and uses whole words ("java" is not "javascript").
    - The result is always an ``int`` between ``MIN_SCORE`` and ``MAX_SCORE``.

    Args:
        job: The posting to score. The description may be empty.
        config: Keywords, technologies, graduation year and weights.
    """
    title = normalize_text(job.title)
    text = f"{title}\n{normalize_text(job.description)}"
    weights = config.weights

    junior = _matcher(config.junior_keywords)
    has_junior_signal = junior.any(text)

    score = _technology_points(text, config.technologies, weights)
    if junior.any(title):
        score += weights.junior_in_title
    elif has_junior_signal:
        score += weights.junior_in_description
    if has_junior_signal and _mentions_year(text, config.graduation_year):
        score += weights.graduation_year
    if not has_junior_signal and _matcher(config.senior_keywords).any(text):
        score -= weights.senior_penalty

    return max(MIN_SCORE, min(score, MAX_SCORE))


def _technology_points(
    text: str, technologies: tuple[str, ...], weights: ScoringWeights
) -> int:
    # find() returns each keyword at most once, so repetition adds nothing.
    found = _matcher(technologies).find(text)
    return min(len(found) * weights.technology, weights.max_technology_points)


def _mentions_year(text: str, year: int | None) -> bool:
    return year is not None and _matcher((str(year),)).any(text)


@lru_cache(maxsize=32)
def _matcher(keywords: tuple[str, ...]) -> KeywordMatcher:
    """Build each matcher once; compiling patterns for every job is wasteful."""
    return KeywordMatcher(keywords)
