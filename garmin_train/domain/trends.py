from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from itertools import chain
from math import isfinite

from garmin_train.domain.catalog import Catalog
from garmin_train.domain.programs import Exercise, is_warmup
from garmin_train.domain.progress import (
    ExerciseSession,
    exercise_progress,
    exercise_sessions,
)
from garmin_train.domain.workout import WorkoutLog


@dataclass(frozen=True)
class Trend:
    previous: ExerciseSession | None
    record: bool
    plateau: bool


def _plateau(sessions: Sequence[ExerciseSession]) -> bool:
    if len(sessions) != 4 or len({session.day for session in sessions}) != 4:
        return False
    baseline = sessions[0].measurements
    weight = baseline[0][1]
    if weight is None:
        return False
    totals = []
    for session in sessions:
        if len(session.measurements) != len(baseline):
            return False
        total = 0
        for reps, load in session.measurements:
            if reps is None or load != weight:
                return False
            total += reps
        totals.append(total)
    return max(totals[1:]) <= totals[0]


def trend(log: WorkoutLog, history: Sequence[WorkoutLog], exercise: Exercise, catalog: Catalog) -> Trend:
    empty = Trend(None, False, False)
    if is_warmup(exercise):
        return empty
    day = date.fromisoformat(log["date"])
    others = (item for item in history if item["activity_id"] != log["activity_id"])
    try:
        sessions = exercise_sessions(
            chain(others, (log,)),
            exercise.name,
            catalog=catalog,
            start=date.min,
            end=day,
            code=exercise.code,
        )
    except ValueError:
        return empty
    if not sessions or (len(sessions) > 1 and sessions[-2].day == day):
        return empty
    current = sessions.pop() if sessions[-1].day == day else None
    if not sessions:
        return empty
    previous = sessions[-1] if len(sessions) == 1 or sessions[-2].day != sessions[-1].day else None
    if current is None:
        return Trend(previous, False, False)
    best = exercise_progress((current,))[0].best
    prior = max((entry.best for entry in exercise_progress(sessions) if entry.best is not None), default=None)
    record = best is not None and prior is not None and best > prior
    comparable = previous is not None and (len(sessions) < 4 or sessions[-4].day != sessions[-3].day)
    return Trend(previous, record, not record and comparable and _plateau([*sessions[-3:], current]))


def volume(log: WorkoutLog) -> tuple[float | None, bool]:
    total = None
    partial = False
    for _, _, reps, weight, _ in log["sets"]:
        if (
            type(reps) is int
            and reps > 0
            and isinstance(weight, (int, float))
            and not isinstance(weight, bool)
            and isfinite(weight)
            and weight >= 0
        ):
            total = (total or 0) + reps * weight
        else:
            partial = True
    return total, partial
