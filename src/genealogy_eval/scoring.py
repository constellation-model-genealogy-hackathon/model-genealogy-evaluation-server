"""A joint score for presence and conditional amount, shared by both report formats."""

from collections import defaultdict
from math import erfc, exp2, sqrt
from statistics import fmean

from .challenge import (
    AMOUNT_WEIGHT,
    CAPABILITIES,
    CAPABILITY_PRESENCE_WEIGHT,
    TEACHER_PRESENCE_WEIGHT,
    ZERO_GUESS_SCORE,
    Cell,
    Challenge,
    Matrix,
    Normalized,
    Split,
)


def grade_cell(
    prediction: Cell,
    observed: float,
    thresholds: tuple[float, ...],
    scale: float,
    default_variance: float,
) -> tuple[float, float]:
    """Return the presence forecast and loss for one capability."""
    if isinstance(prediction, dict):
        mean = prediction["mean"]
        sigma = sqrt(prediction.get("variance", default_variance))
        presence = 0.5 * erfc((-mean / sigma) / sqrt(2)) if sigma else float(mean > 0)
    else:
        mean, sigma = 0.0, 0.0
        presence = prediction
    observed_presence = float(observed > 0)
    loss = CAPABILITY_PRESENCE_WEIGHT * (presence - observed_presence) ** 2
    if not observed_presence:
        return presence, loss
    if isinstance(prediction, float) or presence == 0:
        # The fixed positive-amount baseline has median equal to the challenge scale.
        survival = (exp2(-threshold / scale) for threshold in thresholds)
    elif sigma == 0:
        survival = (float(mean > threshold) for threshold in thresholds)
    else:
        survival = (
            0.5 * erfc(((threshold - mean) / sigma) / sqrt(2)) / presence
            for threshold in thresholds
        )
    return presence, loss + AMOUNT_WEIGHT * fmean(
        (probability - float(observed > threshold)) ** 2
        for probability, threshold in zip(survival, thresholds, strict=True)
    )


def student_loss(challenge: Challenge, student_id: str, predictions: Matrix | None) -> float:
    truth = challenge.truth[student_id]
    thresholds = challenge.thresholds
    teacher_losses = []
    for teacher in challenge.students[student_id].teachers:
        cells = [
            grade_cell(
                predictions[capability][teacher] if predictions is not None else 0.0,
                truth[capability][teacher],
                thresholds,
                challenge.token_scale_m,
                challenge.default_variance,
            )
            for capability in CAPABILITIES
        ]
        teacher_probability = max(probability for probability, _ in cells)
        teacher_used = any(truth[capability][teacher] > 0 for capability in CAPABILITIES)
        teacher_presence_loss = TEACHER_PRESENCE_WEIGHT * (teacher_probability - teacher_used) ** 2
        teacher_losses.append(teacher_presence_loss + fmean(loss for _, loss in cells))
    return fmean(teacher_losses)


def scale_score(loss: float, zero_guess_loss: float) -> float:
    if zero_guess_loss == 0:
        return 100 * (1 - loss)
    if loss <= zero_guess_loss:
        return 100 - (100 - ZERO_GUESS_SCORE) * (loss / zero_guess_loss)
    return max(0, ZERO_GUESS_SCORE * ((1 - loss) / (1 - zero_guess_loss)))


def average_split_loss(challenge: Challenge, losses: dict[str, float]) -> float:
    if challenge.families is None:
        return fmean(losses.values())
    by_family: dict[str, list[float]] = defaultdict(list)
    for student_id, loss in losses.items():
        by_family[challenge.families[student_id]].append(loss)
    return fmean(fmean(family_losses) for family_losses in by_family.values())


def grade_split(
    challenge: Challenge, predictions: Normalized, split: Split, *, partial: bool = False
) -> tuple[float, dict[str, float]]:
    losses = {
        student_id: student_loss(challenge, student_id, predictions[student_id])
        for student_id, student in challenge.students.items()
        if student.split == split and (not partial or student_id in predictions)
    }
    zero_guess_losses = {
        student_id: student_loss(challenge, student_id, None) for student_id in losses
    }
    zero_guess_loss = average_split_loss(challenge, zero_guess_losses)
    overall = scale_score(average_split_loss(challenge, losses), zero_guess_loss)
    return overall, {
        student_id: scale_score(loss, zero_guess_loss) for student_id, loss in losses.items()
    }


def grade(challenge: Challenge, predictions: Normalized) -> dict[Split, float]:
    public_score, _ = grade_split(challenge, predictions, "public")
    private_score, _ = grade_split(challenge, predictions, "private")
    return {"public": public_score, "private": private_score}
