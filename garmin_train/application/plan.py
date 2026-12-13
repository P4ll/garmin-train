from datetime import date, timedelta

from garmin_train.application.ports import Schedule
from garmin_train.domain import plan
from garmin_train.domain.activity import valid_activity_id
from garmin_train.domain.workout import WorkoutLog
from garmin_train.i18n import tr


def calendar_defaults(calendar: Schedule) -> tuple[list[int], dict[str, str]]:
    days, programs = plan.schedule_defaults(calendar.read_schedule())
    refs = dict.fromkeys(calendar.reference(program, from_config=True) for program in programs)
    return days, {ref: calendar.load_program(ref)[0] for ref in refs}


def propose_week(calendar: Schedule, monday: date) -> tuple[plan.Slot, ...]:
    start, _ = plan.week_bounds(monday)
    days, templates = calendar_defaults(calendar)
    return plan.proposed_slots(monday, days, templates, calendar.last_completed_before(start))


def calendar_view(
    calendar: Schedule, reference: date | None, today: date
) -> tuple[date, bool, tuple[plan.Slot, ...]]:
    monday = plan.week_start(reference or today)
    confirmed, slots = calendar.confirmed_week(monday)
    if confirmed:
        return monday, True, slots
    proposal = propose_week(calendar, monday)
    if reference is not None:
        return monday, False, proposal
    if remaining := tuple(slot for slot in proposal if slot.day >= today):
        return monday, False, remaining
    monday += timedelta(days=7)
    confirmed, slots = calendar.confirmed_week(monday)
    return monday, confirmed, slots if confirmed else propose_week(calendar, monday)


def save_week(calendar: Schedule, monday: date, assignments: dict[date, str]) -> None:
    start, end = plan.week_bounds(monday)
    _, titles = calendar_defaults(calendar)
    rows = []
    for day, program in assignments.items():
        if type(day) is not date or not start <= day <= end:
            raise ValueError(tr("Every assignment must be dated within the selected week."))
        reference = calendar.reference(program)
        if reference not in titles:
            titles[reference] = calendar.load_program(reference)[0]
        rows.append((day, reference, titles[reference]))
    calendar.replace_week(start, end, rows)


def link_activity(calendar: Schedule, day: date, activity_id: int) -> None:
    if not valid_activity_id(activity_id):
        raise ValueError(tr("Invalid Garmin activity ID."))
    log = calendar.read_workout(activity_id)
    if not log or log["activity_id"] != activity_id:
        raise ValueError(
            tr("No local strength workout found for Garmin activity {activity_id}.", activity_id=activity_id)
        )
    calendar.link(day, activity_id, date.fromisoformat(log["date"]))


def move_slot(calendar: Schedule, source: date, target: date, version: str) -> None:
    if source == target:
        raise ValueError("Выбери другую дату для переноса.")
    calendar.move(source, target, version)


def unlink_activity(calendar: Schedule, day: date, activity_id: int, version: str) -> None:
    if not valid_activity_id(activity_id):
        raise ValueError("Выбери существующую тренировку Garmin.")
    calendar.unlink(day, activity_id, version)


def completion_suggestions(calendar: Schedule, monday: date) -> dict[date, int]:
    start, end = plan.week_bounds(monday)
    data = calendar.completion_data(start, end)
    if not data:
        return {}
    schedule, linked = data
    return plan.match_completions(schedule, linked, calendar.workout_summaries(start, end))


def unlinked_workouts(calendar: Schedule, start: date, end: date) -> list[WorkoutLog]:
    linked = calendar.linked_activity_ids()
    return [log for log in calendar.workouts(start, end) if log["activity_id"] not in linked]
