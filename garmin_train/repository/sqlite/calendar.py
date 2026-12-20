import json
import os
import tomllib
from collections.abc import Callable, Mapping
from datetime import date
from pathlib import Path
from sqlite3 import Connection
from tempfile import NamedTemporaryFile

from garmin_train.errors import ConflictError, InputError
from garmin_train.models.calendar import Slot, week_bounds, week_start, week_version
from garmin_train.models.exercise import Exercise
from garmin_train.models.program import Program
from garmin_train.repository.filesystem import files
from garmin_train.repository.sqlite.database import read_transaction, write_transaction


def _confirmed(db: Connection, monday: date, slots: tuple[Slot, ...]) -> bool:
    return bool(slots) or db.execute(
        "select 1 from calendar_weeks where monday = ?", (monday.isoformat(),)
    ).fetchone() is not None


def _linked_activity_ids(db: Connection) -> set[int]:
    return {
        row[0] for row in db.execute("select activity_id from calendar_slots where activity_id is not null")
    }


class Calendar:
    def __init__(
        self, root: Path, parse: Callable[[Mapping[str, object]], Program], encode: Callable[[str, list[Exercise]], str]
    ) -> None:
        self.root = root
        self._parse = parse
        self._encode = encode

    def _slot(
        self, day: str, program: str, activity_id: int | None, version: str, snapshot: str | None
    ) -> Slot:
        saved = self._parse(tomllib.loads(snapshot)) if snapshot is not None else None
        return Slot(date.fromisoformat(day), program, activity_id, version, saved)

    def _read_week(self, db: Connection, monday: date) -> tuple[Slot, ...]:
        start, end = week_bounds(monday)
        return tuple(
            self._slot(*row)
            for row in db.execute(
                """select day, program, activity_id, version, snapshot
                   from calendar_slots where day between ? and ? order by day""",
                (start.isoformat(), end.isoformat()),
            )
        )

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

    def week(self, monday: date) -> tuple[Slot, ...]:
        with read_transaction(self.root) as db:
            return self._read_week(db, monday)

    def confirmed_week(self, monday: date) -> tuple[bool, tuple[Slot, ...]]:
        with read_transaction(self.root) as db:
            slots = self._read_week(db, monday)
            return _confirmed(db, monday, slots), slots

    def scheduled_workouts(self, start: date, end: date) -> dict[date, tuple[str, bool]]:
        with read_transaction(self.root) as db:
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
        with read_transaction(self.root) as db:
            row = db.execute(
                """
                select day, program, activity_id, version, snapshot from calendar_slots
                where day >= ? and activity_id is null order by day limit 1
            """,
                (today.isoformat(),),
            ).fetchone()
        return self._slot(*row) if row else None

    def last_completed_before(self, start: date) -> dict[str, str]:
        with read_transaction(self.root) as db:
            return dict(
                db.execute(
                    "select program, max(activity_day) from calendar_slots where activity_day < ? group by program",
                    (start.isoformat(),),
                )
            )

    def linked_activity_ids(self) -> set[int]:
        with read_transaction(self.root) as db:
            return _linked_activity_ids(db)

    def completion_data(self, start: date, end: date) -> tuple[list[tuple[str, str, str, int | None]], set[int]] | None:
        with read_transaction(self.root) as db:
            schedule: list[tuple[str, str, str, int | None]] = db.execute(
                "select day, program, title, activity_id from calendar_slots where day between ? and ?",
                (start.isoformat(), end.isoformat()),
            ).fetchall()
            if not any(activity_id is None for _, _, _, activity_id in schedule):
                return None
            return schedule, _linked_activity_ids(db)

    def review_slots(self, days: dict[int, date]) -> dict[int, list[tuple[Slot, str]]]:
        plans: dict[int, list[tuple[Slot, str]]] = {ident: [] for ident in days}
        if not days:
            return plans
        with read_transaction(self.root) as db:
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
        parsed: dict[str, tuple[Slot, str]] = {}
        for ident, planned, program, linked, version, snapshot, stored_title in rows:
            plan = parsed.get(planned)
            if plan is None:
                plan = self._slot(planned, program, linked, version, snapshot), stored_title
                parsed[planned] = plan
            plans[ident].append(plan)
        return plans

    def replace_week(
        self, start: date, end: date, rows: list[tuple[date, str, str, list[Exercise]]], *, version: str | None = None
    ) -> None:
        with write_transaction(self.root) as db:
            if version is not None:
                slots = self._read_week(db, start)
                if version != week_version(_confirmed(db, start, slots), slots):
                    raise ConflictError("Неделя уже изменилась. Обнови календарь и повтори.")
            db.execute(
                "delete from calendar_slots where day between ? and ? and activity_id is null",
                (start.isoformat(), end.isoformat()),
            )
            for day, reference, title, exercises in rows:
                inserted = db.execute(
                    """insert into calendar_slots (day, program, title, version, snapshot)
                       values (?, ?, ?, lower(hex(randomblob(16))), ?) on conflict(day) do nothing""",
                    (day.isoformat(), reference, title, self._encode(title, exercises)),
                ).rowcount
                if inserted:
                    continue
                existing = db.execute(
                    "select program from calendar_slots where day = ?", (day.isoformat(),)
                ).fetchone()
                assert existing is not None  # The insert conflicted with this day in the same transaction.
                if existing[0] != reference:
                    raise InputError("Cannot change a completed workout on {day}.", day=day)
            db.execute("insert or ignore into calendar_weeks (monday) values (?)", (start.isoformat(),))

    def link(self, day: date, activity_id: int, activity_day: date, *, version: str | None = None) -> None:
        with write_transaction(self.root) as db:
            updated = db.execute(
                """
                update calendar_slots set activity_id = ?, activity_day = ?, version = lower(hex(randomblob(16)))
                where day = ? and activity_id is null and (? is null or version = ?)
                and not exists (select 1 from calendar_slots where activity_id = ?)
            """,
                (activity_id, activity_day.isoformat(), day.isoformat(), version, version, activity_id),
            ).rowcount
            if updated:
                return
            slot = db.execute(
                "select activity_id, version from calendar_slots where day = ?", (day.isoformat(),)
            ).fetchone()
            if version is not None and (slot is None or slot[1] != version):
                raise ConflictError("План изменился. Обнови календарь перед привязкой тренировки.")
            if slot is None:
                raise InputError("No confirmed workout is scheduled on {day}.", day=day)
            if slot[0] is not None:
                raise InputError("Cannot change a completed workout on {day}.", day=day)
            raise InputError("Garmin activity {activity_id} is already linked to a workout.", activity_id=activity_id)

    def move(self, source: date, target: date, version: str) -> None:
        with write_transaction(self.root) as db:
            current = db.execute(
                "select version, activity_id from calendar_slots where day = ?",
                (source.isoformat(),),
            ).fetchone()
            if current != (version, None):
                raise ConflictError(
                    "План уже изменился или тренировка подтверждена. Обнови неделю и повтори."
                )
            if db.execute("select 1 from calendar_slots where day = ?", (target.isoformat(),)).fetchone():
                raise ConflictError("На эту дату уже запланирована тренировка. Выбери другой день.")
            db.execute(
                "update calendar_slots set day = ?, version = lower(hex(randomblob(16))) where day = ?",
                (target.isoformat(), source.isoformat()),
            )
            # Keep the schedule confirmed if its last slot moved to another week.
            db.execute(
                "insert or ignore into calendar_weeks (monday) values (?)", (week_start(source).isoformat(),)
            )

    def unlink(self, day: date, activity_id: int, version: str) -> None:
        with write_transaction(self.root) as db:
            if not db.execute(
                """
                update calendar_slots
                set activity_id = null, activity_day = null, version = lower(hex(randomblob(16)))
                where day = ? and activity_id = ? and version = ?
            """,
                (day.isoformat(), activity_id, version),
            ).rowcount:
                raise ConflictError("Связь с тренировкой уже изменилась. Обнови неделю и повтори.")
