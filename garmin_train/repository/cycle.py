import json
from datetime import date
from pathlib import Path

from garmin_train.domain.cycle import CoachPlan
from garmin_train.domain.plan import week_start
from garmin_train.repository.database import read_transaction, write_transaction


def load_plan(root: Path, program: str) -> CoachPlan:
    with read_transaction(root) as db:
        row = db.execute(
            "select goals, cycle_start, deload_week from coach_plans where program = ?", (program,)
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
    with write_transaction(root) as db:
        db.execute(
            """insert into coach_plans (program, goals, cycle_start, deload_week) values (?, ?, ?, ?)
               on conflict(program) do update set goals=excluded.goals, cycle_start=excluded.cycle_start,
               deload_week=excluded.deload_week""",
            (program, json.dumps(settings.goals, ensure_ascii=False, allow_nan=False),
             week_start(settings.cycle_start).isoformat() if settings.cycle_start else None,
             week_start(settings.deload_week).isoformat() if settings.deload_week else None),
        )
