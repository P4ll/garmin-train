from dataclasses import dataclass
from datetime import date
from typing import TypedDict

from garmin_train.models.exercise import Exercise, Measurements
from garmin_train.models.workout import WorkoutLog


@dataclass(frozen=True)
class ProgramPreview:
    filename: str
    name: str
    exercises: list[Exercise]
    assignments: dict[int, int | None]
    measurements: dict[int, Measurements]
    skipped: list[tuple[int, int, int]]


class ReviewedSet(TypedDict):
    number: int
    index: int
    fields: dict[str, str]
    issues: list[str]
    suggestion: str | None
    previous: tuple[str, str] | None
    before: dict[str, str]


class ReviewGroup(TypedDict):
    name: str
    rows: list[ReviewedSet]


class EditReview(TypedDict):
    review_activity_id: int
    review_groups: list[ReviewGroup]
    previous_day: date | None
    suggested_program: dict[str, str] | None


@dataclass(frozen=True)
class RenamePreview:
    log: WorkoutLog
    current: str
    version: str
