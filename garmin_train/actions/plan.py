from datetime import date, timedelta

from garmin_train.actions.ports import Schedule
from garmin_train.actions.review import select_plan
from garmin_train.domain import plan
from garmin_train.domain.activity import valid_activity_id
from garmin_train.domain.catalog import Catalog
from garmin_train.domain.constants.plan import WEEKDAYS
from garmin_train.domain.plan import Slot, week_start
from garmin_train.domain.programs import Exercise
from garmin_train.domain.workout import WorkoutLog
from garmin_train.i18n import tr


class ScheduleConflict(ValueError):
    pass


def _templates(calendar: Schedule) -> tuple[list[int], dict[str, tuple[str, list[Exercise]]]]:
    days, programs = plan.schedule_defaults(calendar.read_schedule())
    refs = dict.fromkeys(calendar.reference(program, from_config=True) for program in programs)
    return days, {ref: calendar.load_program(ref) for ref in refs}


def calendar_defaults(calendar: Schedule) -> tuple[list[int], dict[str, str]]:
    days, templates = _templates(calendar)
    return days, {ref: title for ref, (title, _) in templates.items()}


def propose_week(calendar: Schedule, monday: date) -> tuple[Slot, ...]:
    start, _ = plan.week_bounds(monday)
    days, templates = calendar_defaults(calendar)
    return plan.proposed_slots(monday, days, templates, calendar.last_completed_before(start))


def calendar_view(
    calendar: Schedule, reference: date | None, today: date
) -> tuple[date, bool, tuple[Slot, ...]]:
    monday = week_start(reference or today)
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
    _, templates = _templates(calendar)
    rows = []
    for day, program in assignments.items():
        if type(day) is not date or not start <= day <= end:
            raise ValueError(tr("Every assignment must be dated within the selected week."))
        reference = calendar.reference(program)
        if reference not in templates:
            templates[reference] = calendar.load_program(reference)
        title, exercises = templates[reference]
        rows.append((day, reference, title, exercises))
    calendar.replace_week(start, end, rows)


def confirm_week(
    calendar: Schedule, schedule: dict[date, str], week: date | None, today: date
) -> tuple[Slot, ...]:
    if schedule:
        monday = week_start(week or min(schedule))
    else:
        monday, confirmed, slots = calendar_view(calendar, week, today)
        if confirmed:
            raise ValueError(
                tr("This week is already confirmed. Use explicit date=program assignments to change it.")
            )
        schedule = {slot.day: slot.program for slot in slots}
    save_week(calendar, monday, schedule)
    return calendar.week(monday)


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
    try:
        calendar.move(source, target, version)
    except plan.CalendarConflict as exc:
        raise ScheduleConflict(str(exc)) from exc


def unlink_activity(calendar: Schedule, day: date, activity_id: int, version: str) -> None:
    if not valid_activity_id(activity_id):
        raise ValueError("Выбери существующую тренировку Garmin.")
    try:
        calendar.unlink(day, activity_id, version)
    except plan.CalendarConflict as exc:
        raise ScheduleConflict(str(exc)) from exc


def completion_suggestions(calendar: Schedule, monday: date, catalog: Catalog) -> dict[date, int]:
    start, end = plan.week_bounds(monday)
    data = calendar.completion_data(start, end)
    if not data:
        return {}
    schedule, linked = data
    logs = calendar.workouts(start, end)
    titles = ((log["activity_id"], log["date"], log.get("program", "")) for log in logs)
    by_title = plan.match_completions(schedule, linked, titles)
    candidates: dict[date, list[int]] = {}
    for log in logs:
        ident = log["activity_id"]
        if ident in linked:
            continue
        day = date.fromisoformat(log["date"])
        selected = None
        if log["sets"]:
            selected = select_plan(log, calendar.review_plans(ident, day), catalog, by_title=False)
        if selected:
            day = selected[0].day
            if not start <= day <= end:
                continue
        elif by_title.get(day) != ident:
            continue
        candidates.setdefault(day, []).append(ident)
    return {day: ids[0] for day, ids in candidates.items() if len(ids) == 1}


def unlinked_workouts(calendar: Schedule, start: date, end: date) -> list[WorkoutLog]:
    linked = calendar.linked_activity_ids()
    return [log for log in calendar.workouts(start, end) if log["activity_id"] not in linked]


def save_schedule(calendar: Schedule, days: list[str], programs: list[str], choices: dict[str, str]) -> None:
    if not days or not programs or set(days).difference(WEEKDAYS) or set(programs).difference(choices):
        raise ValueError("Выбери дни недели и хотя бы одну программу из списка.")
    calendar.save_schedule(days, programs)
