import json
from datetime import date
from pathlib import Path
from typing import Annotated

from pydantic import Field, FiniteFloat, Json, PositiveInt, TypeAdapter

from garmin_train.errors import StorageError
from garmin_train.models.calendar import week_start
from garmin_train.models.coach import CoachPlan
from garmin_train.repository.filesystem import files
from garmin_train.repository.sqlite.database import read_transaction, write_transaction

type _Goals = dict[str, tuple[Annotated[FiniteFloat, Field(gt=0)], PositiveInt]]
_GOALS = TypeAdapter(_Goals)
_STORED_PLAN = TypeAdapter(tuple[Json[_Goals], str | None, str | None])


def load_plan(root: Path, program: str) -> CoachPlan:
    with read_transaction(root) as db:
        row = db.execute(
            "select goals, cycle_start, deload_week from coach_plans where program = ?", (program,)
        ).fetchone()
    if row is None:
        return CoachPlan()
    try:
        goals, start, deload = _STORED_PLAN.validate_python(row, strict=True)
        return CoachPlan(
            goals,
            date.fromisoformat(start) if start is not None else None,
            date.fromisoformat(deload) if deload is not None else None,
        )
    except ValueError:
        raise StorageError() from None


def save_plan(root: Path, program: str, settings: CoachPlan) -> None:
    goals = files.validate_settings(_GOALS, settings.goals)
    with write_transaction(root) as db:
        db.execute(
            """insert into coach_plans (program, goals, cycle_start, deload_week) values (?, ?, ?, ?)
               on conflict(program) do update set goals=excluded.goals, cycle_start=excluded.cycle_start,
               deload_week=excluded.deload_week""",
            (program, json.dumps(goals, ensure_ascii=False, allow_nan=False),
             week_start(settings.cycle_start).isoformat() if settings.cycle_start else None,
             week_start(settings.deload_week).isoformat() if settings.deload_week else None),
        )
