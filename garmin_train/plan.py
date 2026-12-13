from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from garmin_train.catalog import normalize
from garmin_train.i18n import tr
from garmin_train.programs import load_counted_program, program_name
from garmin_train.repositories import files

_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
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


def _week_bounds(monday):
    if monday.weekday():
        raise ValueError(tr("A calendar week must start on Monday."))
    return monday.isoformat(), (monday + timedelta(days=6)).isoformat()


@contextmanager
def _calendar(root):
    with files.training_database(root) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS calendar_slots (
                day TEXT PRIMARY KEY NOT NULL,
                program TEXT NOT NULL,
                title TEXT NOT NULL,
                activity_id INTEGER UNIQUE,
                activity_day TEXT,
                version TEXT NOT NULL
            )
        """)
        if not any(row[1] == "version" for row in db.execute("PRAGMA table_info(calendar_slots)")):
            db.execute("ALTER TABLE calendar_slots ADD COLUMN version TEXT NOT NULL DEFAULT ''")
            db.execute("UPDATE calendar_slots SET version = lower(hex(randomblob(16)))")
        db.execute("CREATE TABLE IF NOT EXISTS calendar_weeks (monday TEXT PRIMARY KEY NOT NULL)")
        yield db


def _reference(reference, root, *, from_config=False):
    if not isinstance(reference, str) or not reference.strip():
        raise ValueError(tr("A calendar program must be a saved name or a .txt/.toml path."))
    path = Path(reference)
    if path.suffix.lower() in (".txt", ".toml"):
        path = path.expanduser()
        if not path.is_absolute() and (from_config or not path.is_file()):
            path = root / path
        return str(path.absolute())
    return reference


def calendar_defaults(root):
    path = root / "plan.toml"
    config = files.read_toml(path) if path.exists() else {}
    if unknown := config.keys() - {"weekdays", "programs"}:
        raise ValueError(tr("Unknown plan.toml fields: {fields}.", fields=", ".join(sorted(unknown))))
    days = config.get("weekdays", _DEFAULT_DAYS)
    if (not isinstance(days, list) or not days or any(day not in _WEEKDAYS for day in days)
            or len(set(days)) != len(days)):
        raise ValueError(tr("plan.toml weekdays must be a non-empty list of unique days from mon to sun."))
    programs = config.get("programs", _DEFAULT_PROGRAMS)
    if not isinstance(programs, list) or not programs:
        raise ValueError(tr("plan.toml programs must be a non-empty list of program references."))
    refs = dict.fromkeys(_reference(program, root, from_config=True) for program in programs)
    titles = {ref: load_counted_program(root, ref)[0] for ref in refs}
    return sorted(_WEEKDAYS.index(day) for day in days), titles


def _read_week(db, bounds):
    return tuple(
        Slot(date.fromisoformat(day), program, activity_id, version)
        for day, program, activity_id, version in db.execute(
            "SELECT day, program, activity_id, version FROM calendar_slots WHERE day BETWEEN ? AND ? ORDER BY day",
            bounds,
        )
    )


def week(root: Path, monday: date) -> tuple[Slot, ...]:
    with _calendar(root) as db:
        return _read_week(db, _week_bounds(monday))


def _confirmed_week(root, monday):
    bounds = _week_bounds(monday)
    with _calendar(root) as db:
        slots = _read_week(db, bounds)
        confirmed = bool(slots) or db.execute(
            "SELECT 1 FROM calendar_weeks WHERE monday = ?", (bounds[0],),
        ).fetchone() is not None
        return confirmed, slots


def scheduled_workouts(root: Path, start: date, end: date) -> dict[date, tuple[str, bool]]:
    with _calendar(root) as db:
        return {date.fromisoformat(day): (title, bool(completed)) for day, title, completed in db.execute("""
            SELECT day, title, activity_id IS NOT NULL FROM calendar_slots WHERE day BETWEEN ? AND ?
        """, (start.isoformat(), end.isoformat()))}


def propose_week(root: Path, monday: date) -> tuple[Slot, ...]:
    start, _ = _week_bounds(monday)
    days, templates = calendar_defaults(root)
    with _calendar(root) as db:
        last_done = dict(db.execute(
            "SELECT program, max(activity_day) FROM calendar_slots WHERE activity_day < ? GROUP BY program", (start,),
        ))
    programs = sorted(templates, key=lambda program: last_done.get(program, ""))
    return tuple(Slot(monday + timedelta(days=offset), programs[i % len(programs)]) for i, offset in enumerate(days))


def calendar_view(root, reference, today):
    monday = week_start(reference or today)
    confirmed, slots = _confirmed_week(root, monday)
    if confirmed:
        return monday, True, slots
    proposal = propose_week(root, monday)
    if reference is not None:
        return monday, False, proposal
    if remaining := tuple(slot for slot in proposal if slot.day >= today):
        return monday, False, remaining
    monday += timedelta(days=7)
    confirmed, slots = _confirmed_week(root, monday)
    return monday, confirmed, slots if confirmed else propose_week(root, monday)


def save_week(root: Path, monday: date, assignments: dict[date, str]) -> None:
    bounds = _week_bounds(monday)
    _, titles = calendar_defaults(root)
    rows = []
    for day, program in assignments.items():
        if type(day) is not date or not bounds[0] <= (day_key := day.isoformat()) <= bounds[1]:
            raise ValueError(tr("Every assignment must be dated within the selected week."))
        reference = _reference(program, root)
        if reference not in titles:
            titles[reference] = load_counted_program(root, reference)[0]
        rows.append((day_key, reference, titles[reference]))

    with _calendar(root) as db:
        db.execute("DELETE FROM calendar_slots WHERE day BETWEEN ? AND ? AND activity_id IS NULL", bounds)
        for row in rows:
            inserted = db.execute(
                """INSERT INTO calendar_slots (day, program, title, version)
                   VALUES (?, ?, ?, lower(hex(randomblob(16)))) ON CONFLICT(day) DO NOTHING""",
                row,
            ).rowcount
            if inserted:
                continue
            day, reference, _ = row
            existing = db.execute("SELECT program FROM calendar_slots WHERE day = ?", (day,)).fetchone()
            if existing[0] != reference:
                raise ValueError(tr("Cannot change a completed workout on {day}.", day=day))
        db.execute("INSERT OR IGNORE INTO calendar_weeks (monday) VALUES (?)", (bounds[0],))


def _valid_activity_id(activity_id):
    return type(activity_id) is int and 0 < activity_id < 2**63


def link_activity(root: Path, day: date, activity_id: int) -> None:
    if not _valid_activity_id(activity_id):
        raise ValueError(tr("Invalid Garmin activity ID."))
    log = files.read_workout(root, activity_id)
    if not log or log["activity_id"] != activity_id:
        raise ValueError(tr("No local strength workout found for Garmin activity {activity_id}.", activity_id=activity_id))
    activity_day = date.fromisoformat(log["date"]).isoformat()
    day = day.isoformat()
    with _calendar(root) as db:
        updated = db.execute("""
            UPDATE calendar_slots SET activity_id = ?, activity_day = ?, version = lower(hex(randomblob(16)))
            WHERE day = ? AND activity_id IS NULL
            AND NOT EXISTS (SELECT 1 FROM calendar_slots WHERE activity_id = ?)
        """, (activity_id, activity_day, day, activity_id)).rowcount
        if updated:
            return
        slot = db.execute("SELECT activity_id FROM calendar_slots WHERE day = ?", (day,)).fetchone()
        if slot is None:
            raise ValueError(tr("No confirmed workout is scheduled on {day}.", day=day))
        if slot[0] is not None:
            raise ValueError(tr("Cannot change a completed workout on {day}.", day=day))
        raise ValueError(tr("Garmin activity {activity_id} is already linked to a workout.", activity_id=activity_id))


def move_slot(root: Path, source: date, target: date, version: str) -> None:
    if source == target:
        raise ValueError("Выбери другую дату для переноса.")
    with _calendar(root) as db:
        current = db.execute(
            "SELECT version, activity_id FROM calendar_slots WHERE day = ?", (source.isoformat(),),
        ).fetchone()
        if current != (version, None):
            raise CalendarConflict("План уже изменился или тренировка подтверждена. Обнови неделю и повтори.")
        if db.execute("SELECT 1 FROM calendar_slots WHERE day = ?", (target.isoformat(),)).fetchone():
            raise CalendarConflict("На эту дату уже запланирована тренировка. Выбери другой день.")
        db.execute("UPDATE calendar_slots SET day = ?, version = lower(hex(randomblob(16))) WHERE day = ?",
                   (target.isoformat(), source.isoformat()))
        # Keep the schedule confirmed if its last slot moved to another week.
        db.execute("INSERT OR IGNORE INTO calendar_weeks (monday) VALUES (?)", (week_start(source).isoformat(),))


def unlink_activity(root: Path, day: date, activity_id: int, version: str) -> None:
    if not _valid_activity_id(activity_id):
        raise ValueError("Выбери существующую тренировку Garmin.")
    with _calendar(root) as db:
        if not db.execute("""
            UPDATE calendar_slots
            SET activity_id = NULL, activity_day = NULL, version = lower(hex(randomblob(16)))
            WHERE day = ? AND activity_id = ? AND version = ?
        """, (day.isoformat(), activity_id, version)).rowcount:
            raise CalendarConflict("Связь с тренировкой уже изменилась. Обнови неделю и повтори.")


def next_slot(root: Path, today: date) -> Slot | None:
    with _calendar(root) as db:
        row = db.execute("""
            SELECT day, program FROM calendar_slots WHERE day >= ? AND activity_id IS NULL ORDER BY day LIMIT 1
        """, (today.isoformat(),)).fetchone()
    return Slot(date.fromisoformat(row[0]), row[1]) if row else None


def completion_suggestions(root: Path, monday: date) -> dict[date, int]:
    names = defaultdict(set)
    pending = {}
    with _calendar(root) as db:
        for day, program, title, activity_id in db.execute(
            "SELECT day, program, title, activity_id FROM calendar_slots WHERE day BETWEEN ? AND ?",
            _week_bounds(monday),
        ):
            names[normalize(program_name(program))].add(program)
            names[normalize(title)].add(program)
            if activity_id is None:
                pending[day] = program
        if not pending:
            return {}
        linked = _linked_activity_ids(db)

    candidates = defaultdict(list)
    for log in files.workout_logs(root):
        day, activity_id = log["date"], log["activity_id"]
        if day not in pending or not _valid_activity_id(activity_id) or activity_id in linked:
            continue
        name = normalize(log["program"])
        if name and names.get(name) == {pending[day]}:
            candidates[day].append(activity_id)
    return {date.fromisoformat(day): ids[0] for day, ids in candidates.items() if len(ids) == 1}


def _linked_activity_ids(db):
    return {row[0] for row in db.execute("SELECT activity_id FROM calendar_slots WHERE activity_id IS NOT NULL")}


def unlinked_workouts(root, start, end):
    with _calendar(root) as db:
        linked = _linked_activity_ids(db)
    first, last = start.isoformat(), end.isoformat()
    return sorted(
        (log for log in files.workout_logs(root)
         if first <= log["date"] <= last and log["activity_id"] not in linked),
        key=lambda log: (log["date"], log["activity_id"]),
        reverse=True,
    )
