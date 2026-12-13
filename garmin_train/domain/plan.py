from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from garmin_train.domain.activity import valid_activity_id
from garmin_train.domain.catalog import normalize
from garmin_train.domain.programs import program_name
from garmin_train.i18n import tr

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DEFAULT_DAYS = ["mon", "wed", "fri"]
_DEFAULT_PROGRAMS = ["back", "legs2", "chest-arm", "legs"]


@dataclass(frozen=True)
class Slot:
    day: date
    program: str
    activity_id: int | None = None
    version: str | None = field(default=None, compare=False, repr=False)


class CalendarConflict(ValueError):
    pass


def week_start(today: date) -> date:
    return today - timedelta(days=today.weekday())


def week_bounds(monday: date) -> tuple[date, date]:
    if monday.weekday():
        raise ValueError(tr("A calendar week must start on Monday."))
    return monday, monday + timedelta(days=6)


def schedule_defaults(config):
    if unknown := config.keys() - {"weekdays", "programs"}:
        raise ValueError(tr("Unknown plan.toml fields: {fields}.", fields=", ".join(sorted(unknown))))
    days = config.get("weekdays", _DEFAULT_DAYS)
    if (
        not isinstance(days, list)
        or not days
        or any(day not in WEEKDAYS for day in days)
        or len(set(days)) != len(days)
    ):
        raise ValueError(tr("plan.toml weekdays must be a non-empty list of unique days from mon to sun."))
    programs = config.get("programs", _DEFAULT_PROGRAMS)
    if not isinstance(programs, list) or not programs:
        raise ValueError(tr("plan.toml programs must be a non-empty list of program references."))
    return sorted(WEEKDAYS.index(day) for day in days), programs


def proposed_slots(monday, days, templates, last_done) -> tuple[Slot, ...]:
    programs = sorted(templates, key=lambda program: last_done.get(program, ""))
    return tuple(
        Slot(monday + timedelta(days=offset), programs[i % len(programs)]) for i, offset in enumerate(days)
    )


def match_completions(schedule, linked, workouts) -> dict[date, int]:
    names = defaultdict(set)
    pending = {}
    for day, program, title, activity_id in schedule:
        names[normalize(program_name(program))].add(program)
        names[normalize(title)].add(program)
        if activity_id is None:
            pending[day] = program

    candidates = defaultdict(list)
    for activity_id, day, title in workouts:
        if day not in pending or not valid_activity_id(activity_id) or activity_id in linked:
            continue
        name = normalize(title)
        if name and names.get(name) == {pending[day]}:
            candidates[day].append(activity_id)
    return {date.fromisoformat(day): ids[0] for day, ids in candidates.items() if len(ids) == 1}
