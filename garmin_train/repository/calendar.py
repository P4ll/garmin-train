import json
import os
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from sqlite3 import Connection
from tempfile import NamedTemporaryFile

from garmin_train.domain.plan import CalendarConflict, Slot, week_bounds, week_start
from garmin_train.domain.programs import Exercise, format_toml
from garmin_train.domain.workout import WorkoutLog
from garmin_train.i18n import tr
from garmin_train.repository import files
from garmin_train.repository.programs import load_counted_program, parse_program

type _ReviewPlan = tuple[Slot, str, list[Exercise], bool]


def _read_week(db: Connection, monday: date) -> tuple[Slot, ...]:
    start, end = week_bounds(monday)
    return tuple(
        Slot(date.fromisoformat(day), program, activity_id, version)
        for day, program, activity_id, version in db.execute(
            "select day, program, activity_id, version from calendar_slots where day between ? and ? order by day",
            (start.isoformat(), end.isoformat()),
        )
    )


def _linked_activity_ids(db: Connection) -> set[int]:
    return {
        row[0] for row in db.execute("select activity_id from calendar_slots where activity_id is not null")
    }


class Calendar:
    def __init__(self, root: Path) -> None:
        self.root = root

    def read_schedule(self) -> dict[str, object]:
        path = self.root / "plan.toml"
        return files.read_toml(path) if path.exists() else {}

    def save_schedule(self, days: list[str], programs: list[str]) -> None:
        path = self.root / "plan.toml"
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.root, delete_on_close=False) as temp:
            for key, values in [("weekdays", days), ("programs", programs)]:
                temp.write(f"{key} = {json.dumps(values, ensure_ascii=False)}\n")
            temp.flush()
            os.fsync(temp.fileno())
            temp.close()
            os.replace(temp.name, path)

    def reference(self, reference: str, *, from_config: bool = False) -> str:
        if not isinstance(reference, str) or not reference.strip():
            raise ValueError(tr("A calendar program must be a saved name or a .txt/.toml path."))
        path = Path(reference)
        if path.suffix.lower() in (".txt", ".toml"):
            path = path.expanduser()
            if not path.is_absolute() and (from_config or not path.is_file()):
                path = self.root / path
            return str(path.absolute())
        return reference

    def load_program(self, reference: str) -> tuple[str, list[Exercise]]:
        return load_counted_program(self.root, reference)

    def read_workout(self, activity_id: int) -> WorkoutLog | None:
        return files.read_workout(self.root, activity_id)

    def workout_summaries(self, start: date, end: date) -> list[tuple[int, str, str]]:
        return files.workout_summaries(self.root, start, end)

    def workouts(self, start: date, end: date) -> list[WorkoutLog]:
        return files.journal_workouts(self.root, start, end)

    @contextmanager
    def _database(self) -> Iterator[Connection]:
        with files.training_database(self.root) as db:
            db.execute("""
                create table if not exists calendar_slots (
                    day text primary key not null,
                    program text not null,
                    title text not null,
                    activity_id integer unique,
                    activity_day text,
                    version text not null,
                    snapshot text
                )
            """)
            columns = {row[1] for row in db.execute("pragma table_info(calendar_slots)")}
            if "snapshot" not in columns:
                db.execute("alter table calendar_slots add column snapshot text")
            if "version" not in columns:
                db.execute("alter table calendar_slots add column version text not null default ''")
                db.execute("update calendar_slots set version = lower(hex(randomblob(16)))")
            db.execute("create table if not exists calendar_weeks (monday text primary key not null)")
            yield db

    def week(self, monday: date) -> tuple[Slot, ...]:
        with self._database() as db:
            return _read_week(db, monday)

    def confirmed_week(self, monday: date) -> tuple[bool, tuple[Slot, ...]]:
        with self._database() as db:
            slots = _read_week(db, monday)
            if slots:
                return True, slots
            row = db.execute(
                "select 1 from calendar_weeks where monday = ?", (monday.isoformat(),)
            ).fetchone()
            return row is not None, slots

    def scheduled_workouts(self, start: date, end: date) -> dict[date, tuple[str, bool]]:
        with self._database() as db:
            return {
                date.fromisoformat(day): (title, bool(completed))
                for day, title, completed in db.execute(
                    """
                select day, title, activity_id is not null from calendar_slots where day between ? and ?
            """,
                    (start.isoformat(), end.isoformat()),
                )
            }

    def next_slot(self, today: date) -> Slot | None:
        with self._database() as db:
            row = db.execute(
                """
                select day, program from calendar_slots where day >= ? and activity_id is null order by day limit 1
            """,
                (today.isoformat(),),
            ).fetchone()
        return Slot(date.fromisoformat(row[0]), row[1]) if row else None

    def last_completed_before(self, start: date) -> dict[str, str]:
        with self._database() as db:
            return dict(
                db.execute(
                    "select program, max(activity_day) from calendar_slots where activity_day < ? group by program",
                    (start.isoformat(),),
                )
            )

    def linked_activity_ids(self) -> set[int]:
        with self._database() as db:
            return _linked_activity_ids(db)

    def completion_data(self, start: date, end: date) -> tuple[list[tuple[str, str, str, int | None]], set[int]] | None:
        with self._database() as db:
            schedule: list[tuple[str, str, str, int | None]] = db.execute(
                "select day, program, title, activity_id from calendar_slots where day between ? and ?",
                (start.isoformat(), end.isoformat()),
            ).fetchall()
            if not any(activity_id is None for _, _, _, activity_id in schedule):
                return None
            return schedule, _linked_activity_ids(db)

    def _review_plan(self, slot: Slot, snapshot: str | None, stored_title: str) -> _ReviewPlan | None:
        if snapshot is not None:
            title, exercises = parse_program(tomllib.loads(snapshot), self.root)
        else:
            try:
                title, exercises = self.load_program(slot.program)
            except (OSError, ValueError):
                if slot.activity_id is None:
                    return None
                title, exercises = stored_title, []
        return slot, title, exercises, snapshot is not None

    def review_plans(self, activity_id: int, day: date) -> list[_ReviewPlan]:
        return self.review_plans_for({activity_id: day})[activity_id]

    def review_plans_for(self, days: dict[int, date]) -> dict[int, list[_ReviewPlan]]:
        plans: dict[int, list[_ReviewPlan]] = {ident: [] for ident in days}
        if not days:
            return plans
        with self._database() as db:
            rows = db.execute(
                """with requested as (
                       select cast(key as integer) as id, value as actual from json_each(?)
                   )
                   select id, day, program, activity_id, version, snapshot, title
                   from requested join calendar_slots
                     on activity_id = id or (activity_id is null
                        and day between date(actual, '-7 days') and coalesce(date(actual, '+7 days'), '9999-12-31')
                        and not exists (select 1 from calendar_slots where activity_id = id))
                   order by day""",
                (json.dumps({ident: str(day) for ident, day in days.items()}),),
            ).fetchall()
        parsed: dict[str, _ReviewPlan] = {}
        for ident, planned, program, linked, version, snapshot, stored_title in rows:
            plan = parsed.get(planned)
            if plan is None:
                slot = Slot(date.fromisoformat(planned), program, linked, version)
                plan = self._review_plan(slot, snapshot, stored_title)
                if plan is None:
                    continue
                parsed[planned] = plan
            plans[ident].append(plan)
        return plans

    def replace_week(self, start: date, end: date, rows: list[tuple[date, str, str, list[Exercise]]]) -> None:
        with self._database() as db:
            db.execute(
                "delete from calendar_slots where day between ? and ? and activity_id is null",
                (start.isoformat(), end.isoformat()),
            )
            for day, reference, title, exercises in rows:
                inserted = db.execute(
                    """insert into calendar_slots (day, program, title, version, snapshot)
                       values (?, ?, ?, lower(hex(randomblob(16))), ?) on conflict(day) do nothing""",
                    (day.isoformat(), reference, title, format_toml(title, exercises)),
                ).rowcount
                if inserted:
                    continue
                existing = db.execute(
                    "select program from calendar_slots where day = ?", (day.isoformat(),)
                ).fetchone()
                assert existing is not None  # The insert conflicted with this day in the same transaction.
                if existing[0] != reference:
                    raise ValueError(tr("Cannot change a completed workout on {day}.", day=day))
            db.execute("insert or ignore into calendar_weeks (monday) values (?)", (start.isoformat(),))

    def link(self, day: date, activity_id: int, activity_day: date) -> None:
        with self._database() as db:
            updated = db.execute(
                """
                update calendar_slots set activity_id = ?, activity_day = ?, version = lower(hex(randomblob(16)))
                where day = ? and activity_id is null
                and not exists (select 1 from calendar_slots where activity_id = ?)
            """,
                (activity_id, activity_day.isoformat(), day.isoformat(), activity_id),
            ).rowcount
            if updated:
                return
            slot = db.execute(
                "select activity_id from calendar_slots where day = ?", (day.isoformat(),)
            ).fetchone()
            if slot is None:
                raise ValueError(tr("No confirmed workout is scheduled on {day}.", day=day))
            if slot[0] is not None:
                raise ValueError(tr("Cannot change a completed workout on {day}.", day=day))
            raise ValueError(
                tr("Garmin activity {activity_id} is already linked to a workout.", activity_id=activity_id)
            )

    def move(self, source: date, target: date, version: str) -> None:
        with self._database() as db:
            current = db.execute(
                "select version, activity_id from calendar_slots where day = ?",
                (source.isoformat(),),
            ).fetchone()
            if current != (version, None):
                raise CalendarConflict(
                    "План уже изменился или тренировка подтверждена. Обнови неделю и повтори."
                )
            if db.execute("select 1 from calendar_slots where day = ?", (target.isoformat(),)).fetchone():
                raise CalendarConflict("На эту дату уже запланирована тренировка. Выбери другой день.")
            db.execute(
                "update calendar_slots set day = ?, version = lower(hex(randomblob(16))) where day = ?",
                (target.isoformat(), source.isoformat()),
            )
            # Keep the schedule confirmed if its last slot moved to another week.
            db.execute(
                "insert or ignore into calendar_weeks (monday) values (?)", (week_start(source).isoformat(),)
            )

    def unlink(self, day: date, activity_id: int, version: str) -> None:
        with self._database() as db:
            if not db.execute(
                """
                update calendar_slots
                set activity_id = null, activity_day = null, version = lower(hex(randomblob(16)))
                where day = ? and activity_id = ? and version = ?
            """,
                (day.isoformat(), activity_id, version),
            ).rowcount:
                raise CalendarConflict("Связь с тренировкой уже изменилась. Обнови неделю и повтори.")
