from dataclasses import dataclass, field
from datetime import date, timedelta

from garmin_train.errors import InputError
from garmin_train.models.program import Program


@dataclass(frozen=True)
class Slot:
    day: date
    program: str
    activity_id: int | None = None
    version: str | None = field(default=None, compare=False, repr=False)
    snapshot: Program | None = field(default=None, compare=False, repr=False)


def week_version(confirmed: bool, slots: tuple[Slot, ...]) -> str:
    if not confirmed:
        return "proposal"
    return "confirmed:" + ",".join(f"{slot.day}:{slot.version}" for slot in slots)


def week_start(today: date) -> date:
    return today - timedelta(days=today.weekday())


def week_bounds(monday: date) -> tuple[date, date]:
    if monday.weekday():
        raise InputError("A calendar week must start on Monday.")
    return monday, monday + timedelta(days=6)


@dataclass(frozen=True)
class CompletionOptions:
    suggested: dict[date, int]
    workouts: list[tuple[int, date, str]]


@dataclass(frozen=True)
class WeekSummary:
    logged_days: set[str]
    scheduled: dict[date, Slot]
    completed: int
    sessions: int
    volume: float
