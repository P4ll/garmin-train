from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from secrets import token_urlsafe
from typing import cast

from garmin_train.errors import ConflictError
from garmin_train.models.activity import STRENGTH
from garmin_train.models.coach import GymBlock, UploadReceipt
from garmin_train.repository.filesystem.files import file_lock
from garmin_train.repository.sqlite.database import read_transaction, write_transaction


def _step(order: int, kind: tuple[int, str], condition: tuple[int, str], value: int | None) -> dict[str, object]:
    kind_id, name = kind
    condition_id, key = condition
    step: dict[str, object] = {
        "type": "ExecutableStepDTO",
        "stepOrder": order,
        "stepType": {"stepTypeId": kind_id, "stepTypeKey": name, "displayOrder": kind_id},
        "endCondition": {
            "conditionTypeId": condition_id,
            "conditionTypeKey": key,
            "displayOrder": condition_id,
            "displayable": True,
        },
        "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target", "displayOrder": 1},
    }
    if value is not None:
        step["endConditionValue"] = value
    return step


def _interval(order: int, block: GymBlock, reps: int | None, weight: float | None) -> dict[str, object]:
    exercise = block["exercise"]
    condition = (10, "reps") if reps else (1, "lap.button")
    step = _step(order, (3, "interval"), condition, reps or None)
    description = exercise.name
    if not reps and (rep_range := block["rec"].rep_range):
        description += f" · {rep_range[0]}–{rep_range[1]}"
    step["description"] = description
    if exercise.code:
        category, variant = exercise.code
        step.update(category=category, exerciseName=variant or "")
    if weight is not None:
        step.update(
            weightValue=round(weight * 1000),
            weightUnit={"unitId": 8, "unitKey": "kilogram", "factor": 1000.0},
        )
    return step


def watch_program(title: str, blocks: Iterable[GymBlock]) -> dict[str, object]:
    sport = {"sportTypeId": 5, "sportTypeKey": STRENGTH, "displayOrder": 5}
    steps: list[dict[str, object]] = []
    for block in blocks:
        exercise = block["exercise"]
        count = cast(int, exercise.count)  # Gym blocks contain counted exercises.
        for number, (reps, weight) in enumerate(block["targets"], 1):
            steps.append(_interval(len(steps) + 1, block, reps, weight))
            if exercise.rest_seconds and number < count:
                steps.append(_step(len(steps) + 1, (5, "rest"), (2, "time"), exercise.rest_seconds))
    return {
        "workoutName": title,
        "sportType": sport,
        "estimatedDurationInSecs": 0,
        "workoutSegments": [{"segmentOrder": 1, "sportType": sport, "workoutSteps": steps}],
    }


@dataclass(frozen=True)
class WatchUploads:
    root: Path

    def receipt(self, version: str) -> UploadReceipt | None:
        with read_transaction(self.root) as db:
            row = db.execute("select attempt, workout_id from watch_uploads where version = ?", (version,)).fetchone()
        return UploadReceipt(*row) if row else None

    @contextmanager
    def reserve(self, version: str, retry: str | None) -> Iterator[Callable[[int], None]]:
        # The file lock spans the network call; SQLite transactions never do.
        with file_lock(self.root / ".watch-upload.lock", "Отправка на часы уже выполняется."):
            receipt = self.receipt(version)
            if receipt and receipt.workout_id is not None:
                raise ConflictError(f"Программа {receipt.workout_id} уже создана в Garmin Connect.")
            if receipt and retry != receipt.attempt:
                raise ConflictError("Проверь библиотеку Garmin Connect и открой тренировку заново.")
            attempt = token_urlsafe(24)
            with write_transaction(self.root) as db:
                db.execute(
                    """insert into watch_uploads(version, attempt) values (?, ?)
                       on conflict(version) do update set attempt = excluded.attempt""",
                    (version, attempt),
                )

            def uploaded(workout_id: int) -> None:
                with write_transaction(self.root) as db:
                    db.execute("update watch_uploads set workout_id = ? where version = ?", (workout_id, version))

            yield uploaded
