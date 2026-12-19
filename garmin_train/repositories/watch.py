from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, cast

from garmin_train.domain.constants.activity import STRENGTH

if TYPE_CHECKING:
    from garmin_train.application.training import GymBlock


def watch_program(title: str, blocks: Iterable[GymBlock]) -> dict[str, object]:
    sport = {"sportTypeId": 5, "sportTypeKey": STRENGTH, "displayOrder": 5}
    steps: list[dict[str, object]] = []

    def add(kind: int, name: str, condition: int, key: str, value: int | None) -> dict[str, object]:
        step: dict[str, object] = {
            "type": "ExecutableStepDTO",
            "stepOrder": len(steps) + 1,
            "stepType": {"stepTypeId": kind, "stepTypeKey": name, "displayOrder": kind},
            "endCondition": {
                "conditionTypeId": condition,
                "conditionTypeKey": key,
                "displayOrder": condition,
                "displayable": True,
            },
            "targetType": {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target", "displayOrder": 1},
        }
        if value is not None:
            step["endConditionValue"] = value
        steps.append(step)
        return step

    for block in blocks:
        exercise = block["exercise"]
        targets = block["targets"]
        count = cast(int, exercise.count)  # Gym blocks contain counted exercises.
        for number, (reps, weight) in enumerate(targets, 1):
            step = add(3, "interval", 10, "reps", reps) if reps else add(3, "interval", 1, "lap.button", None)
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
            if exercise.rest_seconds and number < count:
                add(5, "rest", 2, "time", exercise.rest_seconds)
    return {
        "workoutName": title,
        "sportType": sport,
        "estimatedDurationInSecs": 0,
        "workoutSegments": [{"segmentOrder": 1, "sportType": sport, "workoutSteps": steps}],
    }
