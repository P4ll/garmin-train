from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from garmin_train.domain.plan import week_start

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
