from dataclasses import dataclass

from garmin_train.models.calendar import Slot
from garmin_train.models.coach import Recommendation
from garmin_train.models.exercise import Exercise
from garmin_train.models.progress import Trend
from garmin_train.models.workout import WorkoutLog, WorkoutSet

type ReviewPlan = tuple[Slot, str, list[Exercise], bool]


@dataclass(frozen=True)
class Alignment:
    assignments: tuple[int | None, ...]
    score: float
    reordered: bool
    suggestions: dict[int, int]


@dataclass(frozen=True)
class ExerciseReview:
    name: str
    rows: list[WorkoutSet]
    planned: int | None
    targets: list[tuple[int | None, float | None]]
    deviations: list[int]
    trend: Trend
    advice: Recommendation | None


@dataclass(frozen=True)
class Review:
    plan: ReviewPlan | None
    exercises: list[ExerciseReview]
    matched: int
    total: int
    reordered: bool
    check: list[tuple[WorkoutSet, str | None]]
    volume: float | None
    partial: bool
    change: float | None
    previous: WorkoutLog | None
    records: int


@dataclass(frozen=True)
class WorkoutSummary:
    volume: float | None
    partial: bool
    records: int
    problems: int
