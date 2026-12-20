from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Literal, NotRequired, TypedDict, TypeGuard

from pydantic import AfterValidator, Field, FiniteFloat

STRENGTH = "strength_training"
ACTIVE_SET = "ACTIVE"
REST_SET = "REST"


type ActivityId = Annotated[int, Field(gt=0, lt=2**63)]
type _Number = int | FiniteFloat


def _start_time(value: str) -> str:
    if value:
        datetime.fromisoformat(value)
    return value  # Preserve Garmin's exact timestamp when writing an edit back.


class RecentActivity(TypedDict):
    activityId: ActivityId | Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]
    startTimeLocal: str
    activityName: str


class RecordedExercise(TypedDict, total=False):
    category: str | None
    name: str | None
    probability: _Number | None


class ExerciseSet(TypedDict):
    setType: Literal["ACTIVE", "REST"]
    repetitionCount: NotRequired[_Number | None]
    weight: NotRequired[_Number | None]
    duration: NotRequired[_Number | None]
    messageIndex: NotRequired[int | None]
    wktStepIndex: NotRequired[int | None]
    startTime: NotRequired[Annotated[str, AfterValidator(_start_time)] | None]
    exercises: NotRequired[list[RecordedExercise] | None]


class ExerciseSets(TypedDict):
    exerciseSets: list[ExerciseSet]
    activityId: NotRequired[ActivityId]


class ActivitySets(TypedDict):
    sets: ExerciseSets


class ActivityState(ActivitySets):
    description: str


type SetLabelKey = tuple[int | None, str | None, str | None, str | None]
type SetRanges = Sequence[Sequence[tuple[int, int]]]
type RecordedCode = tuple[str | None, str | None]
type SnapshotRow = tuple[
    str,
    int | None,
    int | None,
    datetime | None,
    float | None,
    float | None,
    float | None,
    list[RecordedCode],
    RecordedCode,
]


def valid_activity_id(activity_id: object) -> TypeGuard[int]:
    return type(activity_id) is int and 0 < activity_id < 2**63
