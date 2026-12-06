"""Challenge configuration, submission validation and public data projections."""

import hashlib
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Annotated, Literal, NotRequired, Self, TypedDict

from pydantic import BaseModel, ConfigDict, Field, RootModel, model_validator

type Capability = Literal["reasoning", "math", "IF", "agentic"]
type Split = Literal["public", "private"]
type ModelID = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")]
type Nonnegative = Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]
type Probability = Annotated[float, Field(strict=True, ge=0, le=1, allow_inf_nan=False)]

CAPABILITIES: tuple[Capability, ...] = ("reasoning", "math", "IF", "agentic")
COOLDOWN_SECONDS = 10 * 60
SCORING_VERSION = "family-balanced-brier-v4"
LEGACY_SCORING = {
    "conditional-brier-v1": {"presence_weight": 0.7},
    "teacher-capability-brier-v2": {
        "presence_weight": 0.7,
        "teacher_presence_share": 0.5,
        "zero_guess_score": 50.0,
    },
    "teacher-capability-brier-v3": {
        "teacher_presence_weight": 0.5,
        "capability_presence_weight": 0.3,
        "amount_weight": 0.2,
        "zero_guess_score": 50.0,
    },
}
TEACHER_PRESENCE_WEIGHT = 0.5
CAPABILITY_PRESENCE_WEIGHT = 0.3
AMOUNT_WEIGHT = 0.2
ZERO_GUESS_SCORE = 50.0
THRESHOLD_MULTIPLIERS = (1 / 16, 1 / 8, 1 / 4, 1 / 2, 1, 2, 4, 8, 16)


class WireModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Gaussian(WireModel):
    mean: Nonnegative
    variance: Nonnegative | None = None

    @model_validator(mode="before")
    @classmethod
    def reject_null_variance(cls, value: object) -> object:
        if isinstance(value, dict) and "variance" in value and value["variance"] is None:
            raise ValueError("Omit variance to use the default")
        return value


type Prediction = Probability | Gaussian


class Amount(TypedDict):
    mean: float
    variance: NotRequired[float]


type Cell = float | Amount
type Matrix = dict[Capability, dict[str, Cell]]
type Normalized = dict[str, Matrix]
type StudentPrediction = dict[ModelID, Probability | dict[ModelID, Prediction]]
type Predictions = dict[ModelID, StudentPrediction]
type Truth = dict[ModelID, dict[Capability, dict[ModelID, Nonnegative]]]


class Submission(RootModel[Predictions]):
    """A teacher-wide probability fills capabilities without an explicit forecast."""


class Student(WireModel):
    split: Split
    teachers: Annotated[list[ModelID], Field(min_length=1)]

    @model_validator(mode="after")
    def unique_teachers(self) -> Self:
        if len(self.teachers) != len(set(self.teachers)):
            raise ValueError("Teacher IDs must be unique within a student")
        return self


class Challenge(WireModel):
    id: ModelID
    token_scale_m: Annotated[float, Field(strict=True, ge=1e-9, le=1e9)]
    students: dict[ModelID, Student]
    truth: Truth
    families: dict[ModelID, ModelID] | None = None
    retired_teachers: frozenset[ModelID] = frozenset()

    @model_validator(mode="after")
    def validate_roster(self) -> Self:
        if {student.split for student in self.students.values()} != {"public", "private"}:
            raise ValueError("The challenge needs both public and private students")
        if self.truth.keys() != self.students.keys():
            raise ValueError("Truth must cover exactly the configured students")
        if self.families is not None and self.families.keys() != self.students.keys():
            raise ValueError("The family map must cover exactly the configured students")
        for student_id, student in self.students.items():
            if self.retired_teachers.intersection(student.teachers):
                raise ValueError("A retired teacher cannot be a candidate")
            truth = self.truth[student_id]
            if truth.keys() != set(CAPABILITIES):
                raise ValueError("Truth must cover all four capabilities for each student")
            if any(values.keys() != set(student.teachers) for values in truth.values()):
                raise ValueError("Truth must state each allowed teacher's count, including zeros")
        return self

    @property
    def default_variance(self) -> float:
        return (self.token_scale_m / 4) ** 2

    @property
    def thresholds(self) -> tuple[float, ...]:
        return tuple(self.token_scale_m * multiplier for multiplier in THRESHOLD_MULTIPLIERS)

    def manifest(self) -> dict[str, object]:
        return {
            "id": self.id,
            "students": {key: value.model_dump() for key, value in self.students.items()},
            "capabilities": CAPABILITIES,
            "cooldown_seconds": COOLDOWN_SECONDS,
        }

    def fingerprint(self, *, scoring_version: str = SCORING_VERSION) -> str:
        # Keep the prior fingerprint settings so the store can recognize the same challenge.
        if scoring_version == SCORING_VERSION:
            weights = {
                "teacher_presence_weight": TEACHER_PRESENCE_WEIGHT,
                "capability_presence_weight": CAPABILITY_PRESENCE_WEIGHT,
                "amount_weight": AMOUNT_WEIGHT,
                "zero_guess_score": ZERO_GUESS_SCORE,
            }
        else:
            weights = LEGACY_SCORING[scoring_version]
        manifest = {
            **self.manifest(),
            # Preserve stored fingerprints across changes to admission timing.
            "cooldown_seconds": 30 * 60,
            "scoring": {
                "version": scoring_version,
                "token_scale_m": self.token_scale_m,
                "default_variance": self.default_variance,
                "amount_thresholds_m": self.thresholds,
                **weights,
            },
        }

        payload = {"manifest": manifest, "truth": self.truth}
        if scoring_version == SCORING_VERSION and self.families is not None:
            payload["families"] = self.families
        if self.retired_teachers:
            payload["retired_teachers"] = sorted(self.retired_teachers)
        return hashlib.sha256(canonical_json(payload).encode()).hexdigest()

    def normalize(self, submission: Submission, *, public_only: bool = False) -> Normalized:
        predictions = submission.root
        if predictions.keys() - self.students.keys():
            raise ValueError("Use student IDs from /v1/challenge.")
        if public_only:
            if not any(self.students[student].split == "public" for student in predictions):
                raise ValueError("Include at least one public student for a dry run.")
        else:
            missing = self.students.keys() - predictions.keys()
            if missing:
                raise ValueError(
                    "Use student IDs from /v1/challenge and include all students."
                    f" Missing: {', '.join(sorted(missing)[:5])}."
                )
        result: Normalized = {}
        for student_id, values in predictions.items():
            student = self.students[student_id]
            result[student_id] = {}
            accepted_teachers = set(student.teachers) | self.retired_teachers
            teacher_wide = {key: value for key, value in values.items() if isinstance(value, float)}
            capability_specific = {
                key: value for key, value in values.items() if isinstance(value, dict)
            }
            if teacher_wide.keys() - accepted_teachers:
                raise ValueError(f"Invalid teacher-wide prediction for {student_id}.")
            if capability_specific.keys() - set(CAPABILITIES):
                raise ValueError(f"Use capability keys for detailed forecasts for {student_id}.")
            for capability in CAPABILITIES:
                teachers = capability_specific.get(capability, {})
                if teachers.keys() - accepted_teachers:
                    raise ValueError(f"Invalid teacher for {student_id} / {capability}.")
                cells: dict[str, Cell] = {}
                for teacher in student.teachers:
                    prediction = teachers.get(teacher, teacher_wide.get(teacher, 0.0))
                    # Adding zero canonicalizes signed zeros while preserving all positive finite values.
                    if isinstance(prediction, Gaussian):
                        amount: Amount = {"mean": prediction.mean + 0.0}
                        if prediction.variance is not None:
                            amount["variance"] = prediction.variance + 0.0
                        cells[teacher] = amount
                    else:
                        cells[teacher] = prediction + 0.0
                result[student_id][capability] = cells
        return result


def canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def unique_object(pairs: Iterable[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON object contains duplicate keys")
        result[key] = value
    return result


def read_challenge(path: Path) -> Challenge:
    try:
        return Challenge.model_validate(
            json.loads(path.read_text(), object_pairs_hook=unique_object)
        )
    except (OSError, ValueError, OverflowError, RecursionError):
        # Validation errors may contain entire rows of held-out ground truth.
        raise ValueError(
            "Could not load challenge. Check its JSON, roster, and truth coverage."
        ) from None
