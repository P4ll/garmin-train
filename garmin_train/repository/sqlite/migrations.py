from collections.abc import Callable
from pathlib import Path
from sqlite3 import Connection, DatabaseError
from typing import cast

from garmin_train.i18n import tr
from garmin_train.models.workout import WorkoutLog
from garmin_train.repository.filesystem.files import read_json
from garmin_train.repository.sqlite.workouts import save_workout


def _initial_schema(db: Connection, root: Path) -> None:
    # Version zero includes both new databases and all layouts from the lazy-DDL repositories.
    for ddl in (
        """create table if not exists workouts (
            activity_id integer primary key,
            date text not null,
            details text not null
        )""",
        """create table if not exists workout_sets (
            activity_id integer not null references workouts(activity_id) on delete cascade,
            position integer not null,
            payload text not null,
            primary key (activity_id, position)
        )""",
        """create table if not exists calendar_slots (
            day text primary key not null,
            program text not null,
            title text not null,
            activity_id integer unique,
            activity_day text,
            version text not null,
            snapshot text
        )""",
        "create table if not exists calendar_weeks (monday text primary key not null)",
        """create table if not exists set_effort (
            activity_id integer not null references workouts(activity_id) on delete cascade,
            set_key text not null,
            rir real not null check (rir in (0, 0.5, 1, 1.5, 2, 2.5, 3, 3.5, 4)),
            primary key (activity_id, set_key)
        )""",
        """create table if not exists coach_turns (
            id integer primary key, chat text not null, question text not null, answer text not null,
            created text not null default (datetime('now', 'localtime'))
        )""",
        """create table if not exists coach_plans (
            program text primary key not null,
            goals text not null,
            cycle_start text,
            deload_week text
        )""",
        """create table if not exists editor_corrections (
            source text not null,
            target text not null,
            primary key (source, target)
        )""",
        """create table if not exists watch_uploads (
            version text primary key not null,
            attempt text not null,
            workout_id integer
        )""",
    ):
        db.execute(ddl)

    columns = {row[1] for row in db.execute("pragma table_info(calendar_slots)")}
    if "snapshot" not in columns:
        db.execute("alter table calendar_slots add column snapshot text")
    if "version" not in columns:
        db.execute("alter table calendar_slots add column version text not null default ''")
        db.execute("update calendar_slots set version = lower(hex(randomblob(16)))")

    if (
        db.execute("select 1 from sqlite_master where type = 'table' and name = 'storage_migrations'").fetchone()
        and db.execute("select 1 from storage_migrations where name = 'workout-json-v1'").fetchone()
    ):
        return  # Deleted or updated workouts must not be restored from their old JSON files.
    for path in sorted((root / "workouts").glob("*.json")):
        log = read_json(path)
        activity_id = log.get("activity_id") if isinstance(log, dict) else None
        if type(activity_id) is not int or str(activity_id) != path.stem:
            raise ValueError(tr("Invalid activity ID in workout journal: {name}", name=path.name))
        save_workout(db, activity_id, cast(WorkoutLog, log))


# Append new migrations; released version numbers are positions in this tuple (starting at one).
MIGRATIONS: tuple[Callable[[Connection, Path], None], ...] = (_initial_schema,)


def schema_version(db: Connection) -> int:
    version = int(db.execute("pragma user_version").fetchone()[0])
    if not 0 <= version <= len(MIGRATIONS):
        raise DatabaseError(tr("Unsupported training database schema version: {version}", version=version))
    return version


def upgrade(db: Connection, root: Path) -> None:
    """Upgrade inside the caller's immediate transaction, including each version bump."""
    current = schema_version(db)
    for version, migrate in enumerate(MIGRATIONS[current:], start=current + 1):
        migrate(db, root)
        db.execute(f"pragma user_version = {version}")
