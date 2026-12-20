from datetime import date, timedelta

from garmin_train.actions.ports import Journal, Schedule
from garmin_train.actions.review import ReviewPlan, select_plan
from garmin_train.actions.workspace import Library
from garmin_train.domain import plan
from garmin_train.domain.activity import valid_activity_id
from garmin_train.domain.constants.plan import WEEKDAYS
from garmin_train.domain.plan import Slot, week_start
from garmin_train.domain.programs import Exercise
from garmin_train.domain.workout import WorkoutLog
from garmin_train.errors import InputError


def _templates(calendar: Schedule, library: Library) -> tuple[list[int], dict[str, tuple[str, list[Exercise]]]]:
    days, programs = plan.schedule_defaults(calendar.read_schedule())
    refs = dict.fromkeys(library.reference(program, from_config=True) for program in programs)
    return days, {ref: library.load(ref) for ref in refs}


def calendar_defaults(calendar: Schedule, library: Library) -> tuple[list[int], dict[str, str]]:
    days, templates = _templates(calendar, library)
    return days, {ref: title for ref, (title, _) in templates.items()}


def propose_week(calendar: Schedule, library: Library, monday: date) -> tuple[Slot, ...]:
    start, _ = plan.week_bounds(monday)
    days, templates = calendar_defaults(calendar, library)
    return plan.proposed_slots(monday, days, templates, calendar.last_completed_before(start))


def calendar_view(
    calendar: Schedule, library: Library, reference: date | None, today: date
) -> tuple[date, bool, tuple[Slot, ...]]:
    monday = week_start(reference or today)
    confirmed, slots = calendar.confirmed_week(monday)
    if confirmed:
        return monday, True, slots
    proposal = propose_week(calendar, library, monday)
    if reference is not None:
        return monday, False, proposal
    if remaining := tuple(slot for slot in proposal if slot.day >= today):
        return monday, False, remaining
    monday += timedelta(days=7)
    confirmed, slots = calendar.confirmed_week(monday)
    return monday, confirmed, slots if confirmed else propose_week(calendar, library, monday)


def save_week(
    calendar: Schedule, library: Library, monday: date, assignments: dict[date, str], *, version: str | None = None
) -> None:
    start, end = plan.week_bounds(monday)
    _, templates = _templates(calendar, library)
    rows = []
    for day, program in assignments.items():
        if type(day) is not date or not start <= day <= end:
            raise InputError("Every assignment must be dated within the selected week.")
        reference = library.reference(program)
        if reference not in templates:
            templates[reference] = library.load(reference)
        title, exercises = templates[reference]
        rows.append((day, reference, title, exercises))
    calendar.replace_week(start, end, rows, version=version)


def confirm_week(
    calendar: Schedule, library: Library, schedule: dict[date, str], week: date | None, today: date
) -> tuple[Slot, ...]:
    version = None
    if schedule:
        monday = week_start(week or min(schedule))
    else:
        monday, confirmed, slots = calendar_view(calendar, library, week, today)
        if confirmed:
            raise InputError("This week is already confirmed. Use explicit date=program assignments to change it.")
        schedule = {slot.day: slot.program for slot in slots}
        version = plan.week_version(False, ())
    save_week(calendar, library, monday, schedule, version=version)
    return calendar.week(monday)


def link_activity(
    calendar: Schedule, journal: Journal, day: date, activity_id: int, *, version: str | None = None
) -> None:
    if not valid_activity_id(activity_id):
        raise InputError("Invalid Garmin activity ID.")
    log = journal.read(activity_id)
    if not log or log["activity_id"] != activity_id:
        raise InputError("No local strength workout found for Garmin activity {activity_id}.", activity_id=activity_id)
    calendar.link(day, activity_id, date.fromisoformat(log["date"]), version=version)


def move_slot(calendar: Schedule, source: date, target: date, version: str) -> None:
    if source == target:
        raise InputError("Выбери другую дату для переноса.")
    calendar.move(source, target, version)


def unlink_activity(calendar: Schedule, day: date, activity_id: int, version: str) -> None:
    if not valid_activity_id(activity_id):
        raise InputError("Выбери существующую тренировку Garmin.")
    calendar.unlink(day, activity_id, version)


def review_plans_for(calendar: Schedule, library: Library, days: dict[int, date]) -> dict[int, list[ReviewPlan]]:
    plans: dict[int, list[ReviewPlan]] = {ident: [] for ident in days}
    for ident, slots in calendar.review_slots(days).items():
        for slot, stored_title in slots:
            try:
                title, exercises = slot.snapshot or library.load(slot.program)
            except (OSError, ValueError):
                if slot.activity_id is None:
                    continue
                title, exercises = stored_title, []
            plans[ident].append((slot, title, exercises, slot.snapshot is not None))
    return plans


def completion_suggestions(calendar: Schedule, library: Library, journal: Journal, monday: date) -> dict[date, int]:
    start, end = plan.week_bounds(monday)
    data = calendar.completion_data(start, end)
    if not data:
        return {}
    schedule, linked = data
    logs = journal.workouts(start, end)
    titles = ((log["activity_id"], log["date"], log.get("program", "")) for log in logs)
    by_title = plan.match_completions(schedule, linked, titles)
    days = {log["activity_id"]: date.fromisoformat(log["date"]) for log in logs
            if log["sets"] and log["activity_id"] not in linked}
    plans = review_plans_for(calendar, library, days)
    catalog = journal.catalog()
    candidates: dict[date, list[int]] = {}
    for log in logs:
        ident = log["activity_id"]
        if ident in linked:
            continue
        day = date.fromisoformat(log["date"])
        selected = None
        if log["sets"]:
            selected = select_plan(log, plans[ident], catalog, by_title=False)
        if selected:
            day = selected[0].day
            if not start <= day <= end:
                continue
        elif by_title.get(day) != ident:
            continue
        candidates.setdefault(day, []).append(ident)
    return {day: ids[0] for day, ids in candidates.items() if len(ids) == 1}


def unlinked_workouts(calendar: Schedule, journal: Journal, start: date, end: date) -> list[WorkoutLog]:
    linked = calendar.linked_activity_ids()
    return [log for log in journal.workouts(start, end) if log["activity_id"] not in linked]


def save_schedule(calendar: Schedule, days: list[str], programs: list[str], choices: dict[str, str]) -> None:
    if not days or not programs or set(days).difference(WEEKDAYS) or set(programs).difference(choices):
        raise InputError("Выбери дни недели и хотя бы одну программу из списка.")
    calendar.save_schedule(days, programs)
