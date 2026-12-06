from math import erfc, sqrt
from pathlib import Path

import pytest

from genealogy_eval.challenge import Challenge, Submission, read_challenge
from genealogy_eval.scoring import grade, grade_cell, scale_score

CHALLENGE = Path("examples/challenge.synthetic.json")


def cell_loss(*args):
    return grade_cell(*args)[1]


def test_perfect_amount_forecasts_score_100_for_both_splits():
    challenge = read_challenge(CHALLENGE)
    payload = {
        student: {
            capability: {
                teacher: {"mean": observed, "variance": 0} for teacher, observed in teachers.items()
            }
            for capability, teachers in capabilities.items()
        }
        for student, capabilities in challenge.truth.items()
    }
    assert grade(challenge, challenge.normalize(Submission(payload))) == {
        "public": 100,
        "private": 100,
    }


def test_probability_report_has_same_amount_loss_at_every_confidence():
    thresholds = (0.5, 1.0, 2.0)
    positive = [cell_loss(p, 1.5, thresholds, 1, 0.0625) for p in (0.2, 0.6, 1.0)]
    negative = [cell_loss(p, 0, thresholds, 1, 0.0625) for p in (0.2, 0.6, 1.0)]
    assert positive[0] - positive[2] == pytest.approx(0.30 * 0.8**2)
    expected = [0.6 * a + 0.4 * b for a, b in zip(positive, negative, strict=True)]
    assert expected[1] < min(expected[0], expected[2])


def test_forecast_format_cannot_change_same_presence_score():
    prediction = {"mean": 1.0, "variance": 4.0}
    probability = 0.5 * erfc(-0.5 / sqrt(2))
    thresholds = (0.5, 1.0, 2.0)
    assert cell_loss(prediction, 0, thresholds, 1, 0.0625) == pytest.approx(
        cell_loss(probability, 0, thresholds, 1, 0.0625)
    )


def test_variance_matters_for_positive_amounts():
    assert cell_loss({"mean": 2.1, "variance": 2}, 0.1, (0.5, 1, 2), 1, 0.0625) < cell_loss(
        {"mean": 2.1, "variance": 0}, 0.1, (0.5, 1, 2), 1, 0.0625
    )


def test_all_zero_scores_50_and_worse_forecasts_stay_ranked():
    challenge = read_challenge(CHALLENGE)
    predictions = challenge.normalize(Submission({student: {} for student in challenge.students}))
    assert grade(challenge, predictions) == {"public": 50.0, "private": 50.0}
    assert 50 > scale_score(0.4, 0.2) > scale_score(0.8, 0.2) > scale_score(1.0, 0.2) == 0
    assert scale_score(0, 0) == 100


def test_retired_teachers_are_ignored_in_submissions():
    original = read_challenge(CHALLENGE)
    challenge = Challenge.model_validate(
        original.model_dump() | {"retired_teachers": ["old-teacher"]}
    )
    student = "demo-public-a"
    prediction = {
        "old-teacher": 1.0,
        "reasoning": {"old-teacher": {"mean": 12.0}},
    }
    assert challenge.manifest() == original.manifest()
    assert challenge.normalize(
        Submission({student: prediction}), public_only=True
    ) == challenge.normalize(Submission({student: {}}), public_only=True)
    with pytest.raises(ValueError, match="Invalid teacher"):
        challenge.normalize(
            Submission({student: {"reasoning": {"unknown-teacher": 1.0}}}), public_only=True
        )


def test_large_family_has_same_weight_as_small_family_within_each_split():
    original = read_challenge(CHALLENGE).model_dump()
    first, second = "demo-public-a", "demo-public-b"
    original["families"] = {
        first: "first-family",
        second: "second-family",
        "demo-private-a": "first-family",
    }
    challenge = Challenge.model_validate(original)
    payload = {student: {} for student in challenge.students}
    payload[first] = {
        capability: {
            teacher: {"mean": observed, "variance": 0} for teacher, observed in teachers.items()
        }
        for capability, teachers in challenge.truth[first].items()
    }
    scores = grade(challenge, challenge.normalize(Submission(payload)))
    for i in range(4):
        copy = f"first-family-copy-{i}"
        original["students"][copy] = original["students"][first]
        original["truth"][copy] = original["truth"][first]
        original["families"][copy] = "first-family"
        payload[copy] = payload[first]
    expanded = Challenge.model_validate(original)
    assert grade(expanded, expanded.normalize(Submission(payload))) == pytest.approx(scores)
    empty = expanded.normalize(Submission(dict.fromkeys(expanded.students, {})))
    assert grade(expanded, empty) == {"public": 50.0, "private": 50.0}
    assert "families" not in expanded.manifest()
