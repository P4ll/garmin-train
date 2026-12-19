from collections.abc import Iterable
from typing import cast

from garmin_train.domain.coach import GymBlock
from garmin_train.domain.constants.activity import STRENGTH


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
