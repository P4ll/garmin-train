import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from sqlite3 import Connection

from garmin_train.domain.cycle import CoachPlan
from garmin_train.domain.plan import week_start
from garmin_train.repositories.files import training_database


@contextmanager
def _database(root: Path) -> Iterator[Connection]:
    with training_database(root) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS coach_plans (
            program TEXT PRIMARY KEY NOT NULL,
            goals TEXT NOT NULL,
            cycle_start TEXT,
            deload_week TEXT
        )""")
        yield db


def load_plan(root: Path, program: str) -> CoachPlan:
    with _database(root) as db:
        row = db.execute(
            "SELECT goals, cycle_start, deload_week FROM coach_plans WHERE program = ?", (program,)
        ).fetchone()
    if row is None:
        return CoachPlan()
    goals, start, deload = row
    return CoachPlan(
        {name: (kg, reps) for name, (kg, reps) in json.loads(goals).items()},
        date.fromisoformat(start) if start else None,
        date.fromisoformat(deload) if deload else None,
    )


def save_plan(root: Path, program: str, settings: CoachPlan) -> None:
    with _database(root) as db:
        db.execute(
            """INSERT INTO coach_plans (program, goals, cycle_start, deload_week) VALUES (?, ?, ?, ?)
               ON CONFLICT(program) DO UPDATE SET goals=excluded.goals, cycle_start=excluded.cycle_start,
               deload_week=excluded.deload_week""",
            (program, json.dumps(settings.goals, ensure_ascii=False, allow_nan=False),
             week_start(settings.cycle_start).isoformat() if settings.cycle_start else None,
             week_start(settings.deload_week).isoformat() if settings.deload_week else None),
        )
