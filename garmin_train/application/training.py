from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from typing import TypedDict

from garmin_train.application import plan
from garmin_train.application.ports import Schedule, TrainingHistory
from garmin_train.domain import coach
from garmin_train.domain.catalog import Catalog
from garmin_train.domain.cycle import CoachPlan
from garmin_train.domain.plan import Slot
from garmin_train.domain.programs import Exercise
from garmin_train.domain.progress import ExerciseSession, exercise_sessions
from garmin_train.domain.workout import WorkoutLog


class GymBlock(TypedDict):
    exercise: Exercise
    rec: coach.Recommendation
    targets: list[tuple[int | None, float | None]]
    last: ExerciseSession | None


@dataclass(frozen=True)
class Prescription:
    title: str
    exercises: list[Exercise]
    recommendations: list[coach.Recommendation]
    steps: dict[int, float]
    coach_plan: CoachPlan

    def pairs(self) -> Iterator[tuple[Exercise, coach.Recommendation]]:
        return zip(self.exercises, self.recommendations, strict=True)


def prescription(
    calendar: Schedule,
    journal: TrainingHistory,
    slot: Slot,
    today: date,
    *,
    logs: Sequence[WorkoutLog] | None = None,
    step_overrides: dict[int, float] | None = None,
) -> Prescription:
    title, exercises = calendar.load_program(slot.program)
    weights = journal.weight_steps(slot.program)
    steps = {
        number: weights[exercise.name]
        for number, exercise in enumerate(exercises, 1)
        if exercise.name in weights
    }
    if step_overrides:
        steps.update(step_overrides)
    if logs is None:
        logs = journal.logs()
    settings = journal.coach_plan(slot.program)
    recommendations = coach.recommend(
        logs, exercises, catalog=journal.catalog(), today=min(today, slot.day), steps=steps,
        plan=settings, workout_day=slot.day, efforts=journal.efforts(logs),
    )
    return Prescription(title, exercises, recommendations, steps, settings)


def upcoming_workout(calendar: Schedule, today: date) -> tuple[Slot | None, bool]:
    upcoming = calendar.next_slot(today)
    if upcoming is not None:
        return upcoming, True

    _, confirmed, slots = plan.calendar_view(calendar, None, today)
    recorded_today = calendar.workout_summaries(today, today)
    upcoming = next((slot for slot in slots if slot.day > today or not recorded_today), None)
    return upcoming, confirmed


def gym_workout(
    calendar: Schedule, journal: TrainingHistory, day: date, today: date
) -> tuple[str, list[GymBlock], bool]:
    _, confirmed, slots = plan.calendar_view(calendar, day, today)
    slot = next((slot for slot in slots if slot.day == day and slot.activity_id is None), None)
    if not slot or day < today:
        raise ValueError("Нет предстоящей тренировки на эту дату. Выбери день в календаре.")
    logs = journal.logs()
    workout = prescription(calendar, journal, slot, today, logs=logs)
    return workout.title, list(_gym_blocks(workout, logs, journal.catalog(), today)), confirmed


def _gym_blocks(
    workout: Prescription, logs: Sequence[WorkoutLog], catalog: Catalog, today: date
) -> Iterator[GymBlock]:
    for exercise, rec in workout.pairs():
        try:
            history = exercise_sessions(
                logs, exercise.name, catalog=catalog, start=date.min, end=today, code=exercise.code
            )
        except ValueError:
            history = []  # Never compare ambiguous records.
        yield {
            "exercise": exercise,
            "rec": rec,
            "targets": coach.set_targets(exercise, rec),
            "last": history[-1] if history else None,
        }
