from collections.abc import Callable, Iterable, Iterator
from datetime import date
from pathlib import Path
from typing import cast

from garmin_train.domain.workout import WorkoutLog
from garmin_train.i18n import tr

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
    logs: Iterable[WorkoutLog],
    start: date,
    end: date,
    path: Path,
    write_csv: Callable[[Path, Iterable[CsvRow]], None],
) -> int:
    if end < start:
        raise ValueError(tr("The end date is before the start date."))
    workouts = [log for log in logs if start <= date.fromisoformat(log["date"]) <= end]
    if not workouts:
        raise ValueError(tr("No saved workouts in this date range."))
    workouts.sort(key=lambda log: (log["date"], log["activity_id"]))
    write_csv(path, _csv_rows(workouts))
    return len(workouts)
