"""A joint score for presence and conditional amount, shared by both report formats."""

from math import erfc, exp2, sqrt
from statistics import fmean

from .challenge import CAPABILITIES, PRESENCE_WEIGHT, Cell, Challenge, Normalized, Split


def cell_loss(
    prediction: Cell,
    observed: float,
    thresholds: tuple[float, ...],
    scale: float,
    default_variance: float,
) -> float:
    """Use Brier loss for presence and ranked probability loss for positive amounts."""
    if isinstance(prediction, dict):
        mean = prediction["mean"]
        sigma = sqrt(prediction.get("variance", default_variance))
        presence = 0.5 * erfc((-mean / sigma) / sqrt(2)) if sigma else float(mean > 0)
    else:
        mean, sigma = 0.0, 0.0
        presence = prediction
    observed_presence = float(observed > 0)
    loss = PRESENCE_WEIGHT * (presence - observed_presence) ** 2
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
    return loss + (1 - PRESENCE_WEIGHT) * observed_presence * fmean(
        (probability - float(observed > threshold)) ** 2
        for probability, threshold in zip(survival, thresholds, strict=True)
    )


def grade_split(
    challenge: Challenge, predictions: Normalized, split: Split
) -> tuple[float, dict[str, float]]:
    thresholds = challenge.thresholds
    default_variance = challenge.default_variance
    losses = {
        student_id: fmean(
            cell_loss(
                predictions[student_id][capability][teacher],
                challenge.truth[student_id][capability][teacher],
                thresholds,
                challenge.token_scale_m,
                default_variance,
            )
            for capability in CAPABILITIES
            for teacher in student.teachers
        )
        for student_id, student in challenge.students.items()
        if student.split == split
    }
    overall = 100 * (1 - fmean(losses.values()))
    return overall, {student_id: 100 * (1 - loss) for student_id, loss in losses.items()}


def grade(challenge: Challenge, predictions: Normalized) -> dict[Split, float]:
    public_score, _ = grade_split(challenge, predictions, "public")
    private_score, _ = grade_split(challenge, predictions, "private")
    return {"public": public_score, "private": private_score}
