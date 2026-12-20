from collections import defaultdict
from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from datetime import date, timedelta

from pydantic import BaseModel, Field, ValidationError, field_validator

from garmin_train.errors import InputError
from garmin_train.models.activity import valid_activity_id
from garmin_train.models.calendar import Slot, week_bounds, week_start, week_version
from garmin_train.models.exercise import Exercise
from garmin_train.models.review import ReviewPlan
from garmin_train.models.workout import WorkoutLog
from garmin_train.services.constants.calendar import (
    DEFAULT_DAYS,
    DEFAULT_PROGRAMS,
    WEEKDAYS,
)
from garmin_train.services.ports import Journal, Schedule
from garmin_train.services.programs.catalog import normalize
from garmin_train.services.programs.programs import Library, program_name
from garmin_train.services.workouts.review import select_plan


class _ScheduleConfig(BaseModel):
    weekdays: list[str] = Field(default=DEFAULT_DAYS, min_length=1)
    programs: list[str] = Field(default=DEFAULT_PROGRAMS, min_length=1)

    @field_validator("weekdays")
    @classmethod
    def _unique_weekdays(cls, days: list[str]) -> list[str]:
        if any(day not in WEEKDAYS for day in days) or len(set(days)) != len(days):
            raise ValueError("Expected unique weekdays.")
        return days


def schedule_defaults(config: Mapping[str, object]) -> tuple[list[int], list[str]]:
    if unknown := config.keys() - _ScheduleConfig.model_fields.keys():
        raise InputError("Unknown plan.toml fields: {fields}.", fields=", ".join(sorted(unknown)))
    try:
        settings = _ScheduleConfig.model_validate(config if isinstance(config, dict) else dict(config), strict=True)
    except ValidationError as exc:
        loc = exc.errors(include_input=False)[0]["loc"]
        if loc[0] == "weekdays":
            raise InputError("plan.toml weekdays must be a non-empty list of unique days from mon to sun.") from None
        if len(loc) > 1:
            raise InputError("A calendar program must be a saved name or a .txt/.toml path.") from None
        raise InputError("plan.toml programs must be a non-empty list of program references.") from None
    return sorted(WEEKDAYS.index(day) for day in settings.weekdays), settings.programs


def proposed_slots(
    monday: date, days: Iterable[int], templates: Iterable[str], last_done: Mapping[str, str]
) -> tuple[Slot, ...]:
    programs = sorted(templates, key=lambda program: last_done.get(program, ""))
    return tuple(
        Slot(monday + timedelta(days=offset), programs[i % len(programs)]) for i, offset in enumerate(days)
    )


def match_completions(
    schedule: Iterable[tuple[str, str, str, int | None]],
    linked: AbstractSet[int],
    workouts: Iterable[tuple[int, str, str]],
) -> dict[date, int]:
    names: defaultdict[str, set[str]] = defaultdict(set)
    pending = {}
    for day, program, title, activity_id in schedule:
        names[normalize(program_name(program))].add(program)
        names[normalize(title)].add(program)
        if activity_id is None:
            pending[day] = program

    candidates: defaultdict[str, list[int]] = defaultdict(list)
    for activity_id, day, title in workouts:
        if day not in pending or not valid_activity_id(activity_id) or activity_id in linked:
            continue
        name = normalize(title)
        if name and names.get(name) == {pending[day]}:
            candidates[day].append(activity_id)
    return {date.fromisoformat(day): ids[0] for day, ids in candidates.items() if len(ids) == 1}


def _templates(calendar: Schedule, library: Library) -> tuple[list[int], dict[str, tuple[str, list[Exercise]]]]:
    days, programs = schedule_defaults(calendar.read_schedule())
    refs = dict.fromkeys(library.reference(program, from_config=True) for program in programs)
    return days, {ref: library.load(ref) for ref in refs}


def calendar_defaults(calendar: Schedule, library: Library) -> tuple[list[int], dict[str, str]]:
    days, templates = _templates(calendar, library)
    return days, {ref: title for ref, (title, _) in templates.items()}


def propose_week(calendar: Schedule, library: Library, monday: date) -> tuple[Slot, ...]:
    start, _ = week_bounds(monday)
    days, templates = calendar_defaults(calendar, library)
    return proposed_slots(monday, days, templates, calendar.last_completed_before(start))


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
    start, end = week_bounds(monday)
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
        version = week_version(False, ())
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
    start, end = week_bounds(monday)
    data = calendar.completion_data(start, end)
    if not data:
        return {}
    schedule, linked = data
    logs = journal.workouts(start, end)
    titles = ((log["activity_id"], log["date"], log.get("program", "")) for log in logs)
    by_title = match_completions(schedule, linked, titles)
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


def schedule_programs(
    calendar: Schedule, library: Library, slots: tuple[Slot, ...], filename: str | None = None
) -> tuple[dict[str, str], str | None]:
    _, programs = calendar_defaults(calendar, library)
    selected = None
    for name, path in library.templates().items():
        reference = path.stem if path.suffix == ".txt" else str(path)
        if reference not in programs:
            try:
                programs[reference] = library.load(reference)[0]
            except (OSError, ValueError):
                continue  # Only readable templates with set counts can be scheduled.
        if name == filename:
            selected = reference
    for slot in slots:
        programs.setdefault(slot.program, program_name(slot.program))
    return programs, selected


def schedule_choices(calendar: Schedule, library: Library) -> tuple[list[int], dict[str, str], dict[str, str]]:
    days, selected = calendar_defaults(calendar, library)
    choices = selected.copy()
    for reference in [*library.list_programs(), *library.personal().values()]:
        ref = str(reference)
        if ref not in choices:
            try:
                choices[ref] = library.load(ref)[0]
            except ValueError:
                continue  # Numbered review templates cannot be scheduled.
    return days, selected, choices
