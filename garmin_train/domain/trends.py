from collections import Counter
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


def plateau(sessions: Sequence[ExerciseSession]) -> bool:
    if len(sessions) < 4 or (len(sessions) > 4 and sessions[-5].day == sessions[-4].day):
        return False
    recent = sessions[-4:]
    if len({session.day for session in recent}) != 4:
        return False
    baseline = recent[0].measurements
    totals = []
    for session in recent:
        if len(session.measurements) != len(baseline):
            return False
        total = 0
        for index, (reps, load) in enumerate(session.measurements):
            if reps is None or load is None or load != baseline[index][1]:
                return False
            total += reps
        totals.append(total)
    return max(totals[1:]) <= totals[0]


def record_days(sessions: Sequence[ExerciseSession]) -> set[date]:
    """A shared day sets a baseline but cannot award a record to an individual workout."""
    counts = Counter(session.day for session in sessions)
    records = set()
    prior = None
    for entry in exercise_progress(sessions):
        if entry.best is not None and (prior is None or entry.best > prior):
            if prior is not None and counts[entry.day] == 1:
                records.add(entry.day)
            prior = entry.best
    return records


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
    sessions.append(current)
    record = day in record_days(sessions)
    return Trend(previous, record, not record and plateau(sessions))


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
