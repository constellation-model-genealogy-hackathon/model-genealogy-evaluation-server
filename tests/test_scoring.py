from math import erfc, sqrt
from pathlib import Path

import pytest

from genealogy_eval.challenge import Submission, read_challenge
from genealogy_eval.scoring import cell_loss, grade

CHALLENGE = Path("examples/challenge.synthetic.json")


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
    assert positive[0] - positive[2] == pytest.approx(0.7 * 0.8**2)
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
