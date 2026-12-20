from dataclasses import dataclass, field
from datetime import date
from typing import Literal, TypedDict

from garmin_train.models.calendar import week_start
from garmin_train.models.exercise import Exercise
from garmin_train.models.progress import ExerciseSession

type Phase = Literal["standard", "hypertrophy", "strength", "recovery"]
_CYCLE: tuple[Phase, ...] = ("hypertrophy", "hypertrophy", "strength", "recovery")


@dataclass(frozen=True)
class CoachPlan:
    goals: dict[str, tuple[float, int]] = field(default_factory=dict)
    cycle_start: date | None = None
    deload_week: date | None = None

    def phase(self, day: date) -> Phase:
        monday = week_start(day)
        if self.deload_week and monday == week_start(self.deload_week):
            return "recovery"
        if not self.cycle_start:
            return "standard"
        week = (monday - week_start(self.cycle_start)).days // 7
        return _CYCLE[week % len(_CYCLE)] if week >= 0 else "standard"


@dataclass(frozen=True)
class Recommendation:
    name: str
    sets: int
    rep_range: tuple[int, int] | None
    weight_kg: float | None
    reason: str
    set_weights: tuple[float, ...] = ()


@dataclass(frozen=True)
class UploadReceipt:
    attempt: str
    workout_id: int | None


class GymBlock(TypedDict):
    exercise: Exercise
    rec: Recommendation
    targets: list[tuple[int | None, float | None]]
    last: ExerciseSession | None
