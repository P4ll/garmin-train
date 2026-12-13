from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from math import isfinite
from typing import cast

from garmin_train.domain.activity import kg
from garmin_train.domain.catalog import Catalog, normalize
from garmin_train.domain.constants.coach import (
    AMBIGUOUS_EXERCISE_REASON,
    RECENT_DAYS,
    STARTING_LOAD_REASON,
)
from garmin_train.domain.programs import Exercise, require_set_counts
from garmin_train.domain.progress import ExerciseSession, exercise_sessions
from garmin_train.domain.workout import WorkoutLog
from garmin_train.i18n import tr


@dataclass(frozen=True)
class Recommendation:
    name: str
    sets: int
    rep_range: tuple[int, int] | None
    weight_kg: float | None
    reason: str


def recommend(
    workouts: Sequence[WorkoutLog],
    exercises: Sequence[Exercise],
    *,
    catalog: Catalog,
    today: date,
    rep_range: tuple[int, int] = (8, 12),
    steps: Mapping[int, float] | None = None,
) -> list[Recommendation]:
    require_set_counts(exercises)
    if (
        len(rep_range) != 2
        or any(type(reps) is not int for reps in rep_range)
        or not 0 < rep_range[0] <= rep_range[1]
    ):
        raise ValueError(tr("The rep range must contain two positive integers in ascending order."))
    steps = {} if steps is None else steps
    if any(
        type(number) is not int
        or not 1 <= number <= len(exercises)
        or type(step) not in (int, float)
        or not isfinite(step)
        or step <= 0
        for number, step in steps.items()
    ):
        raise ValueError(tr("Use one positive kg increment per exercise, e.g. --step-kg 2=2.5."))

    labels = [normalize(exercise.name) for exercise in exercises]
    label_counts = Counter(labels)
    variant_counts = Counter(exercise.code for exercise in exercises if exercise.code and exercise.code[1])
    result = []
    for number, (exercise, label) in enumerate(zip(exercises, labels, strict=True), 1):
        count = exercise.count
        assert count is not None
        code = exercise.code
        if (code and code[0] == "WARM_UP") or label in {"warm up", "warmup", "разминка"}:
            result.append(Recommendation(exercise.name, count, None, None, tr("Warm-up only; keep it easy.")))
            continue
        weight = None
        if label_counts[label] > 1 or (code is not None and variant_counts[code] > 1):
            reason = tr(AMBIGUOUS_EXERCISE_REASON)
        else:
            try:
                sessions = exercise_sessions(
                    workouts, exercise.name, catalog=catalog, start=date.min, end=today, code=code
                )
            except ValueError:
                reason = tr(
                    "Could not safely match exercise history. Confirm the recorded exercise before using it."
                )
            else:
                weight, reason = _prescribe(sessions, count, today, rep_range, steps.get(number))
        result.append(Recommendation(exercise.name, count, rep_range, weight, reason))
    return result


def _working_load(session: ExerciseSession, count: int) -> tuple[float, int] | None:
    if len(session.measurements) != count:
        return None
    weight = session.measurements[0][1]
    if weight is None or any(reps is None or kg != weight for reps, kg in session.measurements):
        return None
    return weight, min(reps for reps, _ in session.measurements if reps is not None)


def _prescribe(
    sessions: Sequence[ExerciseSession],
    count: int,
    today: date,
    rep_range: tuple[int, int],
    step: float | None,
) -> tuple[float | None, str]:
    if not sessions:
        return None, tr(STARTING_LOAD_REASON)
    latest = sessions[-1]
    if (today - latest.day).days > RECENT_DAYS:
        return None, tr(
            "After a long break from this exercise, start lighter and aim for the bottom of the rep range."
        )
    # Same-day activities are not separate evidence, and their set order is unknown.
    prior = sessions[-2] if len(sessions) > 1 else None
    if prior is not None and prior.day == latest.day:
        return None, tr(STARTING_LOAD_REASON)
    current = _working_load(latest, count)
    if current is None:
        return None, tr(STARTING_LOAD_REASON)
    weight, lowest = current
    previous = None
    if (
        prior is not None
        and (today - prior.day).days <= RECENT_DAYS
        and (len(sessions) < 3 or sessions[-3].day != prior.day)
    ):
        previous = _working_load(prior, count)
    if previous is not None:
        previous_weight, previous_lowest = previous
        if previous_weight != weight:
            return None, tr(STARTING_LOAD_REASON)
        if lowest < rep_range[0] and previous_lowest < rep_range[0]:
            return None, tr(
                "The last two comparable sessions missed the rep minimum. Use a lighter load you can control."
            )
        if min(lowest, previous_lowest) >= rep_range[1]:
            if step is not None and isfinite(next_weight := weight + step) and next_weight > weight:
                return next_weight, tr(
                    "All sets reached the top of the range twice. Add the available increment."
                )
            return weight, tr(
                "All sets reached the top of the range twice. Repeat the load without a known increment."
            )
    return weight, tr("Repeat the recorded load. Build toward the top of the rep range before increasing.")


def set_targets(exercise: Exercise, recommendation: Recommendation) -> list[tuple[int | None, float | None]]:
    if not exercise.measurements:
        return [(None, recommendation.weight_kg)] * cast(int, exercise.count)
    targets = []
    for values in exercise.measurements:
        weight = kg(values["weight"]) if "weight" in values else recommendation.weight_kg
        targets.append((values.get("repetitionCount"), weight))
    return targets
