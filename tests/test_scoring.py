"""Specification of score_job().

The tests describe behaviour (order, limits, edge cases), not a formula, so the
weights can be tuned without breaking them.
"""

from pathlib import Path
from typing import Any

import pytest

from jobradar.config import ScoringConfig, ScoringWeights, load_config
from jobradar.models import JobPosting, JobSource, JobStatus
from jobradar.scoring import score_job

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config"

WEIGHTS = ScoringWeights(
    junior_in_title=40,
    junior_in_description=25,
    technology=8,
    max_technology_points=24,
    graduation_year=15,
    senior_penalty=15,
)
CONFIG = ScoringConfig(
    junior_keywords=("junior", "nyutdannet", "graduate"),
    senior_keywords=("senior*", "erfaren"),
    technologies=("java", "python", "react", "sql", ".net"),
    graduation_year=2027,
    weights=WEIGHTS,
)


def score(
    title: str, description: str = "", config: ScoringConfig = CONFIG, **extra: Any
) -> int:
    job = JobPosting(
        source=JobSource.NAV,
        external_id="job-1",
        title=title,
        description=description,
        url="https://example.com/job-1",
        status=JobStatus.ACTIVE,
        **extra,
    )
    return score_job(job, config)


def with_weights(**weights: int) -> ScoringConfig:
    return CONFIG.model_copy(update={"weights": WEIGHTS.model_copy(update=weights)})


# ---- Example postings, best first ----------------------------------------


def test_example_jobs_are_ranked_from_best_to_worst() -> None:
    scores = [
        score("Graduate utvikler 2027", "Java, Python og SQL."),
        score("Junior utvikler", "Vi bruker Java."),
        score("Utvikler", "Passer for deg som er nyutdannet. Vi bruker Java."),
        score("Utvikler", "Vi bruker Java."),
        score("Utvikler", "Vi søker en erfaren profil. Vi bruker Java."),
    ]

    assert scores == sorted(scores, reverse=True)
    assert len(set(scores)) == len(scores)  # no ties


# ---- Junior signal --------------------------------------------------------


def test_junior_title_beats_junior_description() -> None:
    in_title = score("Junior utvikler")
    in_description = score("Utvikler", "For deg som er nyutdannet.")

    assert in_title > in_description > score("Utvikler")


def test_several_junior_words_do_not_add_up() -> None:
    assert score("Junior graduate utvikler") == score("Junior utvikler")
    assert score("Utvikler", "Junior. Nyutdannet.") == score("Utvikler", "Junior.")


# ---- Technologies ---------------------------------------------------------


def test_each_different_technology_adds_points() -> None:
    assert (
        score("Utvikler", "Java, SQL.")
        > score("Utvikler", "Java.")
        > score("Utvikler", "Cobol.")
    )


def test_repeated_technology_counts_once() -> None:
    assert score("Java-utvikler", "Java, JAVA og java.") == score("Java-utvikler")


def test_technology_points_are_capped() -> None:
    three = score("Utvikler", "Java, Python, React.")

    assert score("Utvikler", "Java, Python, React, SQL og .NET.") == three


def test_technologies_match_whole_words() -> None:
    assert score("Utvikler", "JavaScript.") == score("Utvikler")
    assert score("Utvikler", "ASP.NET.") > score("Utvikler")


# ---- Graduation year ------------------------------------------------------


def test_graduation_year_adds_points() -> None:
    with_year = score("Graduate utvikler", "Oppstart august 2027.")

    assert with_year > score("Graduate utvikler", "Oppstart august 2026.")


def test_graduation_year_is_a_whole_number() -> None:
    assert score("Junior utvikler", "Ref. 120275.") == score("Junior utvikler")


def test_graduation_year_needs_a_junior_signal() -> None:
    # Late in 2026 almost every ad mentions 2027 as a deadline or start date.
    assert score("Utvikler", "Søknadsfrist 10.01.2027.") == score("Utvikler")


def test_unknown_graduation_year_is_ignored() -> None:
    config = CONFIG.model_copy(update={"graduation_year": None})

    with_year = score("Junior utvikler", "Start 2027.", config)
    assert with_year == score("Junior utvikler", "", config)


# ---- Senior words ---------------------------------------------------------


def test_senior_words_lower_the_score_without_junior_signal() -> None:
    assert score("Java-utvikler", "Du blir seniorutvikler.") < score("Java-utvikler")


@pytest.mark.parametrize(
    ("title", "description"),
    [("Junior utvikler", ""), ("Utvikler", "For deg som er nyutdannet.")],
)
def test_senior_colleagues_do_not_lower_a_junior_job(
    title: str, description: str
) -> None:
    with_senior = f"{description} Du får en senior mentor."

    assert score(title, with_senior) == score(title, description)


# ---- Limits and edge cases ------------------------------------------------


def test_score_is_an_int() -> None:
    assert type(score("Junior utvikler", "Java.")) is int


def test_score_never_exceeds_100() -> None:
    assert score("Junior utvikler", "Java.", with_weights(junior_in_title=500)) == 100


def test_score_never_goes_below_0() -> None:
    assert score("Utvikler", "Senior.", with_weights(senior_penalty=500)) == 0


def test_empty_description_and_no_signals_scores_0() -> None:
    assert score("Utvikler") == 0


def test_empty_profile_does_not_crash() -> None:
    config = CONFIG.model_copy(update={"technologies": (), "graduation_year": None})

    assert score("Junior utvikler", "Java 2027.", config) > 0


def test_weights_come_from_the_configuration() -> None:
    zero = with_weights(**dict.fromkeys(ScoringWeights.model_fields, 0))

    assert score("Junior utvikler 2027", "Java og SQL.", zero) == 0


def test_case_and_norwegian_dashes_do_not_matter() -> None:
    assert score("JUNIOR UTVIKLER – JAVA") == score("junior utvikler - java")


def test_default_configuration_ranks_junior_first() -> None:
    config = load_config(REPO_CONFIG, REPO_CONFIG / "profile.example.yaml").scoring

    junior = score("Junior utvikler", "Java og Spring Boot.", config)
    assert junior > score("Utvikler", "Java og Spring Boot.", config)
