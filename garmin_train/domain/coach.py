from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from math import isfinite
from typing import TypedDict, cast

from garmin_train.domain.activity import kg
from garmin_train.domain.catalog import Catalog, normalize
from garmin_train.domain.constants.coach import (
    AMBIGUOUS_EXERCISE_REASON,
    HISTORY_DAYS,
    HISTORY_SESSIONS,
    PHASE_LABELS,
    PHASE_RANGES,
    RECENT_DAYS,
    STARTING_LOAD_REASON,
)
from garmin_train.domain.cycle import CoachPlan
from garmin_train.domain.programs import Exercise, is_warmup, require_set_counts
from garmin_train.domain.progress import ExerciseSession, exercise_sessions
from garmin_train.domain.trends import plateau
from garmin_train.domain.workout import WorkoutLog
from garmin_train.i18n import tr


@dataclass(frozen=True)
class Recommendation:
    name: str
    sets: int
    rep_range: tuple[int, int] | None
    weight_kg: float | None
    reason: str
    set_weights: tuple[float, ...] = ()


class GymBlock(TypedDict):
    exercise: Exercise
    rec: Recommendation
    targets: list[tuple[int | None, float | None]]
    last: ExerciseSession | None


def goal_options(exercises: Sequence[Exercise]) -> dict[int, str]:
    labels = [normalize(exercise.name) for exercise in exercises]
    label_counts = Counter(labels)
    variants = Counter(ex.code for ex in exercises if ex.code and ex.code[1])
    return {
        number: ex.name
        for number, (ex, label) in enumerate(zip(exercises, labels, strict=True), 1)
        if not is_warmup(ex) and label_counts[label] == 1 and (ex.code is None or variants[ex.code] <= 1)
    }


def recommend(
    workouts: Sequence[WorkoutLog],
    exercises: Sequence[Exercise],
    *,
    catalog: Catalog,
    today: date,
    rep_range: tuple[int, int] = (8, 12),
    steps: Mapping[int, float] | None = None,
    plan: CoachPlan | None = None,
    workout_day: date | None = None,
    efforts: Mapping[tuple[int, int], float] | None = None,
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

    phase = plan.phase(workout_day or today) if plan else "standard"
    options = goal_options(exercises)
    result = []
    for number, exercise in enumerate(exercises, 1):
        count = exercise.count
        assert count is not None
        code = exercise.code
        if is_warmup(exercise):
            result.append(Recommendation(exercise.name, count, None, None, tr("Warm-up only; keep it easy.")))
            continue
        target = PHASE_RANGES.get(phase, rep_range)
        loads: tuple[float, ...] = ()
        if number not in options:
            reason = tr(AMBIGUOUS_EXERCISE_REASON)
        else:
            try:
                sessions = exercise_sessions(
                    workouts,
                    exercise.name,
                    catalog=catalog,
                    start=date.min,
                    end=today,
                    code=code,
                    efforts=efforts,
                )
            except ValueError:
                reason = tr(
                    "Could not safely match exercise history. Confirm the recorded exercise before using it."
                )
            else:
                goal = plan.goals.get(exercise.name) if plan else None
                if goal and phase == "standard":
                    target = (max(1, goal[1] - min(4, goal[1] // 3)), goal[1])
                training = sessions
                if plan and (plan.cycle_start or plan.deload_week):
                    training = [s for s in sessions if plan.phase(s.day) != "recovery"]
                loads, reason = _prescribe(
                    training, count, today, target, steps.get(number), phase == "recovery"
                )
                if goal:
                    reason = f"{_goal_progress(sessions, *goal)} {reason}"
        if phase != "standard":
            reason = f"{tr(PHASE_LABELS[phase])} · {reason}"
        uniform = bool(loads) and loads.count(loads[0]) == len(loads)
        result.append(
            Recommendation(
                exercise.name, count, target, loads[0] if uniform else None, reason, () if uniform else loads
            )
        )
    return result


def _goal_progress(sessions: Sequence[ExerciseSession], kg_target: float, reps: int) -> str:
    best = max(
        (
            kg
            for session in sessions
            for n, kg in session.measurements
            if n is not None and n >= reps and kg is not None
        ),
        default=None,
    )
    if best is not None and best >= kg_target:
        return tr("Goal reached: {kg:g} kg × {reps}.", kg=kg_target, reps=reps)
    result = tr("Goal: {kg:g} kg × {reps}.", kg=kg_target, reps=reps)
    if best is not None:
        result += " " + tr("Best at this rep count or higher: {kg:g} kg.", kg=best)
    return result


def _loads(session: ExerciseSession, count: int) -> tuple[float, ...]:
    if len(session.measurements) != count:
        return ()
    weights = tuple(
        weight for reps, weight in session.measurements if reps is not None and weight is not None
    )
    return weights if len(weights) == count else ()


def _hard(session: ExerciseSession) -> bool:
    return session.min_rir is not None and session.min_rir <= 1


def _minimum(session: ExerciseSession) -> int:
    return min(reps for reps, _ in session.measurements if reps is not None)


def _prescribe(
    sessions: Sequence[ExerciseSession],
    count: int,
    today: date,
    rep_range: tuple[int, int],
    step: float | None,
    recovery: bool,
) -> tuple[tuple[float, ...], str]:
    if not sessions:
        return (), tr(STARTING_LOAD_REASON)
    latest = sessions[-1]
    if (today - latest.day).days > RECENT_DAYS:
        return (), tr(
            "After a long break from this exercise, start lighter and aim for the bottom of the rep range."
        )
    loads = _loads(latest, count)
    if not loads or (len(sessions) > 1 and sessions[-2].day == latest.day):
        return (), tr(STARTING_LOAD_REASON)
    if recovery:
        reduced = tuple(_recovery_weight(weight, step) for weight in loads)
        if any(old > 0 and new == 0 for old, new in zip(loads, reduced, strict=True)):
            reduced = ()
        return reduced, tr("Deload week: use a lighter load and leave at least three reps in reserve.")

    # Do not bridge a day with multiple sessions: their order is unknown.
    start = len(sessions) - 1
    while start > max(0, len(sessions) - HISTORY_SESSIONS):
        previous_day = sessions[start - 1].day
        if (today - previous_day).days > HISTORY_DAYS or (
            start > 1 and sessions[start - 2].day == previous_day
        ):
            break
        start -= 1
    recent = sessions[start:]
    prior = recent[-2] if len(recent) > 1 and (today - recent[-2].day).days <= RECENT_DAYS else None
    previous = _loads(prior, count) if prior else ()
    comparable = [session for session in recent if _loads(session, count) == loads]
    low, high = rep_range
    strained = sum(_hard(session) or _minimum(session) < low for session in comparable)
    if prior and previous == loads and _minimum(latest) < low and _minimum(prior) < low:
        return (), tr(
            "The last two comparable sessions missed the rep minimum. Use a lighter load you can control."
        ) + " " + tr("Consider a deload week in the calendar.")
    if (prior and _hard(latest) and _hard(prior)) or (
        len(comparable) >= 5 and 2 * strained >= len(comparable)
    ):
        return (), tr("Repeated high effort or missed reps. Use a lighter load.") + " " + tr(
            "Consider a deload week in the calendar."
        )
    if _hard(latest) or (prior and _hard(prior)):
        return loads, tr("Near failure recently. Repeat the weight with at least two reps in reserve.")
    mixed = loads.count(loads[0]) != len(loads)
    if previous and previous != loads and not mixed:
        return (), tr(STARTING_LOAD_REASON)

    if prior and previous:
        ready = [
            weight == old_weight and a is not None and b is not None and min(a, b) >= high
            for (a, weight), (b, old_weight) in zip(latest.measurements, prior.measurements, strict=True)
        ]
        if all(ready) or (mixed and any(ready)):
            return _progress_loads(loads, ready, step)
    if plateau(recent):
        return loads, tr(
            "Plateau over four sessions. Try one extra rep on the first set before adding weight."
        )
    return loads, tr("Repeat the recorded load. Build toward the top of the rep range before increasing.")


def _progress_loads(
    loads: tuple[float, ...], ready: list[bool], step: float | None
) -> tuple[tuple[float, ...], str]:
    if step:
        raised = tuple(w + step if ok else w for w, ok in zip(loads, ready, strict=True))
        if all(isfinite(w) for w in raised) and raised != loads:
            if all(ready):
                return raised, tr("All sets reached the top of the range twice. Add the available increment.")
            return raised, tr("Increase only sets that reached the top of the range twice.")
    if all(ready):
        return loads, tr(
            "All sets reached the top of the range twice. Repeat the load without a known increment."
        )
    return loads, tr("Repeat the load until an available weight increment is set.")


def _recovery_weight(weight: float, step: float | None) -> float:
    reduced = weight * 0.85
    if step and isfinite(reduced / step):
        return round(int(reduced / step) * step, 3)
    return round(reduced, 3)


def set_targets(exercise: Exercise, recommendation: Recommendation) -> list[tuple[int | None, float | None]]:
    weights = recommendation.set_weights or (recommendation.weight_kg,) * cast(int, exercise.count)
    if not exercise.measurements:
        return [(None, weight) for weight in weights]
    return [
        (values.get("repetitionCount"), kg(values["weight"]) if "weight" in values else weight)
        for values, weight in zip(exercise.measurements, weights, strict=True)
    ]
