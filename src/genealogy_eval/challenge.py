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
COOLDOWN_SECONDS = 30 * 60
SCORING_VERSION = "conditional-brier-v1"
PRESENCE_WEIGHT = 0.7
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
type Predictions = dict[ModelID, dict[Capability, dict[ModelID, Prediction]]]
type Truth = dict[ModelID, dict[Capability, dict[ModelID, Nonnegative]]]


class Submission(RootModel[Predictions]):
    """Missing capabilities and teachers predict zero."""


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

    @model_validator(mode="after")
    def validate_roster(self) -> Self:
        if {student.split for student in self.students.values()} != {"public", "private"}:
            raise ValueError("The challenge needs both public and private students")
        if self.truth.keys() != self.students.keys():
            raise ValueError("Truth must cover exactly the configured students")
        for student_id, student in self.students.items():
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

    def fingerprint(self) -> str:
        # Preserve the persisted fingerprint format without publishing scoring parameters.
        manifest = {
            **self.manifest(),
            "scoring": {
                "version": SCORING_VERSION,
                "token_scale_m": self.token_scale_m,
                "default_variance": self.default_variance,
                "presence_weight": PRESENCE_WEIGHT,
                "amount_thresholds_m": self.thresholds,
            },
        }

        payload = {"manifest": manifest, "truth": self.truth}
        return hashlib.sha256(canonical_json(payload).encode()).hexdigest()

    def normalize(self, submission: Submission, *, public_only: bool = False) -> Normalized:
        predictions = submission.root
        required = {
            student_id
            for student_id, student in self.students.items()
            if not public_only or student.split == "public"
        }
        missing = required - predictions.keys()
        if missing or predictions.keys() - self.students.keys():
            scope = "all public" if public_only else "all"
            message = f"Use student IDs from /v1/challenge and include {scope} students."
            if missing:
                message += f" Missing: {', '.join(sorted(missing)[:5])}."
            raise ValueError(message)
        result: Normalized = {}
        for student_id, values in predictions.items():
            student = self.students[student_id]
            result[student_id] = {}
            allowed_teachers = set(student.teachers)
            for capability in CAPABILITIES:
                teachers = values.get(capability, {})
                if teachers.keys() - allowed_teachers:
                    raise ValueError(f"Invalid teacher for {student_id} / {capability}.")
                cells: dict[str, Cell] = {}
                for teacher in student.teachers:
                    prediction = teachers.get(teacher, 0.0)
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
