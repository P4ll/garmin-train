from collections.abc import Callable, Iterable, Iterator
from datetime import date
from pathlib import Path
from typing import cast

from garmin_train.errors import InputError
from garmin_train.models.workout import WorkoutLog
from garmin_train.services.ports import TrainingHistory

type CsvRow = tuple[str | int | float | None, ...]


def _csv_text(text: str) -> str:
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def _csv_rows(workouts: Iterable[WorkoutLog]) -> Iterator[CsvRow]:
    yield ("date", "activity_id", "program", "set", "exercise", "reps", "weight_kg", "duration_sec")
    for log in workouts:
        for number, name, reps, weight, duration in log["sets"]:
            yield (
                log["date"],
                log["activity_id"],
                _csv_text(log["program"]),
                number,
                _csv_text(cast(str, name)),
                reps,
                weight,
                duration,
            )


def export(
    journal: TrainingHistory,
    start: date,
    end: date,
    path: Path,
    write_csv: Callable[[Path, Iterable[CsvRow]], None],
) -> int:
    if end < start:
        raise InputError("The end date is before the start date.")
    workouts = journal.workouts(start, end)
    if not workouts:
        raise InputError("No saved workouts in this date range.")
    workouts.sort(key=lambda log: (log["date"], log["activity_id"]))
    write_csv(path, _csv_rows(workouts))
    return len(workouts)
