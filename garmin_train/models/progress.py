from dataclasses import dataclass
from datetime import date
from typing import TypedDict

from garmin_train.models.workout import WorkoutLog


@dataclass(frozen=True)
class ExerciseSession:
    day: date
    measurements: tuple[tuple[int | None, float | None], ...]
    min_rir: float | None = None


@dataclass(frozen=True)
class DayProgress:
    day: date
    best: tuple[float, int] | None
    volume_kg: float | None
    partial_volume: bool


@dataclass(frozen=True)
class Trend:
    previous: ExerciseSession | None
    record: bool
    plateau: bool


class HistoryRow(TypedDict):
    day: date
    workouts: list[WorkoutLog]
    weight: float | None
    reps: int | None
    volume: float | None
    partial: bool
