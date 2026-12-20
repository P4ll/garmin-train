from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date

from garmin_train.errors import InputError, UpstreamError
from garmin_train.models.calendar import Slot
from garmin_train.models.coach import CoachPlan, GymBlock, Recommendation
from garmin_train.models.exercise import Catalog, Exercise
from garmin_train.models.program import Exercises
from garmin_train.models.workout import WorkoutLog
from garmin_train.services.planning import calendar as planning
from garmin_train.services.ports import Journal, Schedule, TrainingHistory
from garmin_train.services.programs.programs import Library
from garmin_train.services.training import coach, trends
from garmin_train.services.training.coach import goal_options
from garmin_train.services.training.progress import exercise_sessions
from garmin_train.services.workspace import GarminAccess


@dataclass(frozen=True)
class Prescription:
    title: str
    exercises: Exercises
    recommendations: list[Recommendation]
    steps: dict[int, float]
    coach_plan: CoachPlan

    def targets(self, index: int) -> list[tuple[int | None, float | None]] | None:
        exercise, rec = self.exercises[index], self.recommendations[index]
        if exercise.measurements or rec.set_weights:
            return coach.set_targets(exercise, rec)
        return None

    def goal_names(self) -> dict[int, str]:
        return goal_options(self.exercises)

    def pairs(self) -> Iterator[tuple[Exercise, Recommendation]]:
        return zip(self.exercises, self.recommendations, strict=True)


def prescription(
    library: Library,
    journal: TrainingHistory,
    slot: Slot,
    today: date,
    *,
    logs: Sequence[WorkoutLog] | None = None,
    step_overrides: dict[int, float] | None = None,
) -> Prescription:
    title, exercises = slot.snapshot or library.load(slot.program)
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


def upcoming_workout(
    calendar: Schedule, library: Library, journal: TrainingHistory, today: date
) -> tuple[Slot | None, bool]:
    upcoming = calendar.next_slot(today)
    if upcoming is not None:
        return upcoming, True

    _, confirmed, slots = planning.calendar_view(calendar, library, None, today)
    recorded_today = journal.workout_summaries(today, today)
    upcoming = next((slot for slot in slots if slot.day > today or not recorded_today), None)
    return upcoming, confirmed


def gym_workout(
    calendar: Schedule, library: Library, journal: TrainingHistory, day: date, today: date
) -> tuple[str, list[GymBlock], bool]:
    _, confirmed, slots = planning.calendar_view(calendar, library, day, today)
    slot = next((slot for slot in slots if slot.day == day and slot.activity_id is None), None)
    if not slot or day < today:
        raise InputError("Нет предстоящей тренировки на эту дату. Выбери день в календаре.")
    logs = journal.logs()
    workout = prescription(library, journal, slot, today, logs=logs)
    return workout.title, list(_gym_blocks(workout, logs, journal.catalog(), today)), confirmed


def send_to_watch(access: GarminAccess, payload: dict[str, object], version: str, retry: str | None) -> None:
    upload_errors: tuple[type[Exception], ...] = (*access.errors, ValueError, UpstreamError)
    push_errors: tuple[type[Exception], ...] = (*upload_errors, KeyError)

    watch = access.connect()
    with access.uploads.reserve(version, retry) as uploaded:
        try:
            workout_id = watch.upload_program(payload)
        except upload_errors:
            raise UpstreamError(
                "Загрузка не подтверждена. Перед повтором проверь библиотеку Garmin Connect."
            ) from None
        uploaded(workout_id)  # A failed push must not cause a second upload.
    try:
        watch.push_program(workout_id)
    except push_errors:
        raise UpstreamError(
            f"Программа {workout_id} создана, отправка на часы не подтверждена. "
            "Отправь её из библиотеки Garmin Connect."
        ) from None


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


def advice_for(workout: Prescription | None) -> list[Recommendation]:
    if not workout:
        return []
    advice = []
    reasons: set[str] = set()
    for exercise, rec in workout.pairs():
        if not rec.rep_range or exercise.measurements:
            continue
        if rec.weight_kg is None and not rec.set_weights:
            if rec.reason in reasons:
                continue
            reasons.add(rec.reason)
        advice.append(rec)
    advice.sort(key=lambda rec: rec.weight_kg is None and not rec.set_weights)
    return advice[:3]


def weekly_volume(logs: Sequence[WorkoutLog]) -> float:
    return sum(trends.volume(log)[0] or 0 for log in logs)


def planned_exercises(calendar: Schedule, library: Library, day: date, reference: str, today: date) -> Exercises:
    _, _, slots = planning.calendar_view(calendar, library, day, today)
    target = Slot(day, reference)
    slot = next((slot for slot in slots if slot == target), None)
    if day < today or slot is None:
        raise InputError("Эта тренировка больше не запланирована. Открой календарь заново.")
    return (slot.snapshot or library.load(reference))[1]


def save_goals(
    journal: Journal, reference: str, goals: dict[str, tuple[float, int]], start: date | None, deload: date | None
) -> None:
    journal.save_plan(reference, CoachPlan(goals, start, deload))
