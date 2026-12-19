from collections import defaultdict
from collections.abc import Mapping
from datetime import date, timedelta

from garmin_train.actions import plan, training
from garmin_train.actions.programs import schedule_programs
from garmin_train.actions.workspace import Workspace
from garmin_train.domain.plan import Slot


def week_days(monday: date) -> list[date]:
    return [monday + timedelta(days=offset) for offset in range(7)]


class Week:
    def __init__(self, workspace: Workspace, reference: date | None, today: date) -> None:
        self.workspace = workspace
        self.reference = reference
        self.today = today
        self.monday, self.confirmed, slots = plan.calendar_view(workspace.calendar, reference, today)
        self.days = week_days(self.monday)
        self.recorded: defaultdict[date, list[tuple[int, str]]] = defaultdict(list)
        if self.monday <= today:
            for activity_id, day, name in workspace.calendar.workout_summaries(self.monday, min(self.days[-1], today)):
                self.recorded[date.fromisoformat(day)].append((activity_id, name))
        if not self.confirmed:
            slots = tuple(slot for slot in slots if slot.day >= today and slot.day not in self.recorded)
        self.slots = slots
        self.by_day = {slot.day: slot for slot in slots}
        self.editable = self.confirmed or any(day >= today and day not in self.recorded for day in self.days)

    def draft(self, program: str | None) -> Slot:
        if program is None:
            raise ValueError("Выбери доступную программу из библиотеки.")
        if self.reference is None or self.reference < self.today:
            raise ValueError("Выбери сегодняшнюю или будущую дату.")
        previous = self.by_day.get(self.reference)
        if self.reference in self.recorded or (previous and previous.activity_id is not None):
            raise ValueError("На этот день уже есть запись тренировки. Выбери другую дату.")
        return Slot(self.reference, program)

    def completion_options(self, editing: bool) -> dict[str, object]:
        if editing or not self.confirmed or not any(
            slot.activity_id is None and slot.day <= self.today for slot in self.slots
        ):
            return {"suggested": {}, "workouts": []}
        calendar = self.workspace.calendar
        suggested = plan.completion_suggestions(calendar, self.monday, self.workspace.journal.catalog())
        start = self.monday - timedelta(days=7)
        end = min(self.today, self.monday + timedelta(days=13))
        workouts = [
            (log["activity_id"], date.fromisoformat(log["date"]), log["program"])
            for log in plan.unlinked_workouts(calendar, start, end)
        ]
        return {"suggested": suggested, "workouts": workouts}

    def focus(self, requested: Slot | None) -> tuple[Slot | None, bool]:
        if requested:
            return requested, not self.confirmed
        focus = next((slot for slot in self.slots if slot.day >= self.today and slot.activity_id is None), None)
        show_upcoming = self.days[-1] >= self.today and (not self.confirmed or focus is None)
        if show_upcoming and (upcoming := self.workspace.calendar.next_slot(self.today)):
            return upcoming, False
        return focus, focus is not None and not self.confirmed

    def coach(self, focus: Slot | None) -> dict[str, object]:
        workout = None
        targets = {}
        error = None
        if focus:
            try:
                workout = training.prescription(self.workspace.calendar, self.workspace.journal, focus, self.today)
                targets = {
                    i: values for i in range(len(workout.recommendations)) if (values := workout.targets(i)) is not None
                }
            except (OSError, ValueError) as exc:
                error = str(exc)
        return {
            "workout": workout,
            "title": workout.title if workout else None,
            "steps": workout.steps if workout else {},
            "recommendations": workout.recommendations if workout else [],
            "goal_names": workout.goal_names() if workout else {},
            "targets": targets,
            "coach_error": error,
        }

    def context(self) -> dict[str, object]:
        return {
            "monday": self.monday,
            "today": self.today,
            "days": self.days,
            "previous": self.monday - timedelta(days=7),
            "following": self.monday + timedelta(days=7),
            "confirmed": self.confirmed,
            "by_day": self.by_day,
            "recorded": self.recorded,
            "editable": self.editable,
        }


def save_assignments(workspace: Workspace, monday: date, selected: Mapping[date, str]) -> None:
    slots = workspace.calendar.week(monday)
    programs, _ = schedule_programs(workspace, slots)
    completed = {slot.day for slot in slots if slot.activity_id is not None}
    assignments = {}
    for day, program in selected.items():
        if not program or day in completed:
            continue
        if program not in programs:
            raise ValueError("Выбери программу из списка.")
        assignments[day] = program
    if not assignments and not completed:
        raise ValueError("Выбери хотя бы одну тренировку, чтобы подтвердить неделю.")
    plan.save_week(workspace.calendar, monday, assignments)
