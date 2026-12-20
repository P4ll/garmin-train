from collections import defaultdict
from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import cast

from garmin_train.domain.activity import valid_activity_id
from garmin_train.domain.catalog import normalize
from garmin_train.domain.constants.plan import DEFAULT_DAYS, DEFAULT_PROGRAMS, WEEKDAYS
from garmin_train.domain.programs import Exercise, program_name
from garmin_train.errors import InputError


@dataclass(frozen=True)
class Slot:
    day: date
    program: str
    activity_id: int | None = None
    version: str | None = field(default=None, compare=False, repr=False)
    snapshot: tuple[str, list[Exercise]] | None = field(default=None, compare=False, repr=False)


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


def schedule_defaults(config: Mapping[str, object]) -> tuple[list[int], list[str]]:
    if unknown := config.keys() - {"weekdays", "programs"}:
        raise InputError("Unknown plan.toml fields: {fields}.", fields=", ".join(sorted(unknown)))
    days = config.get("weekdays", DEFAULT_DAYS)
    if (
        not isinstance(days, list)
        or not days
        or any(day not in WEEKDAYS for day in days)
        or len(set(days)) != len(days)
    ):
        raise InputError("plan.toml weekdays must be a non-empty list of unique days from mon to sun.")
    programs = config.get("programs", DEFAULT_PROGRAMS)
    if not isinstance(programs, list) or not programs:
        raise InputError("plan.toml programs must be a non-empty list of program references.")
    return sorted(WEEKDAYS.index(day) for day in cast(list[str], days)), cast(list[str], programs)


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
