from typing import NotRequired, TypedDict

from pydantic import FiniteFloat

from garmin_train.models.activity import SetLabelKey

# Journal row order: set number, exercise, reps, weight (kg), duration (s).
type WorkoutSet = list[int | str | FiniteFloat | None]
type StoredLabelKey = list[int | str | None] | SetLabelKey


class WorkoutLog(TypedDict):
    activity_id: int
    date: str
    sets: list[WorkoutSet]
    program: NotRequired[str]
    label_keys: NotRequired[list[StoredLabelKey | None]]
    note_only: NotRequired[list[int]]
    revision: NotRequired[str]
    program_from_garmin: NotRequired[bool]
