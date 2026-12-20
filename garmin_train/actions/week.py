from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from garmin_train.actions import plan, training
from garmin_train.actions.ports import Journal, Schedule
from garmin_train.actions.programs import schedule_programs
from garmin_train.actions.workspace import Library
from garmin_train.domain.plan import Slot, week_version
from garmin_train.domain.workout import WorkoutLog
from garmin_train.errors import ConflictError, InputError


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


def summarize_week(monday: date, scheduled: tuple[Slot, ...], history: Sequence[WorkoutLog]) -> WeekSummary:
    start = monday.isoformat()
    logs = [log for log in history if log["date"] >= start]
    return WeekSummary(
        logged_days={log["date"] for log in logs},
        scheduled={slot.day: slot for slot in scheduled},
        completed=sum(slot.activity_id is not None for slot in scheduled),
        sessions=len(logs),
        volume=training.weekly_volume(logs),
    )


def week_days(monday: date) -> list[date]:
    return [monday + timedelta(days=offset) for offset in range(7)]


class Week:
    def __init__(
        self, calendar: Schedule, library: Library, journal: Journal, reference: date | None, today: date
    ) -> None:
        self.calendar = calendar
        self.library = library
        self.journal = journal
        self.reference = reference
        self.today = today
        self.monday, self.confirmed, slots = plan.calendar_view(calendar, library, reference, today)
        self.version = week_version(self.confirmed, slots)
        self.days = week_days(self.monday)
        self.recorded: defaultdict[date, list[tuple[int, str]]] = defaultdict(list)
        if self.monday <= today:
            for activity_id, day, name in journal.workout_summaries(self.monday, min(self.days[-1], today)):
                self.recorded[date.fromisoformat(day)].append((activity_id, name))
        if not self.confirmed:
            slots = tuple(slot for slot in slots if slot.day >= today and slot.day not in self.recorded)
        self.slots = slots
        self.by_day = {slot.day: slot for slot in slots}
        self.editable = self.confirmed or any(day >= today and day not in self.recorded for day in self.days)

    def draft(self, program: str | None) -> Slot:
        if program is None:
            raise InputError("Выбери доступную программу из библиотеки.")
        if self.reference is None or self.reference < self.today:
            raise InputError("Выбери сегодняшнюю или будущую дату.")
        previous = self.by_day.get(self.reference)
        if self.reference in self.recorded or (previous and previous.activity_id is not None):
            raise InputError("На этот день уже есть запись тренировки. Выбери другую дату.")
        return Slot(self.reference, program)

    def completion_options(self, editing: bool) -> CompletionOptions:
        if editing or not self.confirmed or not any(
            slot.activity_id is None and slot.day <= self.today for slot in self.slots
        ):
            return CompletionOptions({}, [])
        suggested = plan.completion_suggestions(self.calendar, self.library, self.journal, self.monday)
        start = self.monday - timedelta(days=7)
        end = min(self.today, self.monday + timedelta(days=13))
        workouts = [
            (log["activity_id"], date.fromisoformat(log["date"]), log["program"])
            for log in plan.unlinked_workouts(self.calendar, self.journal, start, end)
        ]
        return CompletionOptions(suggested, workouts)

    def focus(self, requested: Slot | None) -> tuple[Slot | None, bool]:
        if requested:
            return requested, not self.confirmed
        focus = next((slot for slot in self.slots if slot.day >= self.today and slot.activity_id is None), None)
        show_upcoming = self.days[-1] >= self.today and (not self.confirmed or focus is None)
        if show_upcoming and (upcoming := self.calendar.next_slot(self.today)):
            return upcoming, False
        return focus, focus is not None and not self.confirmed

    def coach(self, focus: Slot) -> training.Prescription:
        return training.prescription(self.library, self.journal, focus, self.today)


def save_assignments(
    calendar: Schedule, library: Library, monday: date, selected: Mapping[date, str], *, version: str
) -> None:
    confirmed, slots = calendar.confirmed_week(monday)
    if week_version(confirmed, slots) != version:
        raise ConflictError("Неделя уже изменилась. Обнови календарь и повтори.")
    programs, _ = schedule_programs(calendar, library, slots)
    completed = {slot.day for slot in slots if slot.activity_id is not None}
    assignments = {}
    for day, program in selected.items():
        if not program or day in completed:
            continue
        if program not in programs:
            raise InputError("Выбери программу из списка.")
        assignments[day] = program
    if not assignments and not completed:
        raise InputError("Выбери хотя бы одну тренировку, чтобы подтвердить неделю.")
    plan.save_week(calendar, library, monday, assignments, version=version)
