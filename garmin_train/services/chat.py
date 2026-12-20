from collections.abc import Iterator
from datetime import date
from functools import partial
from json import dumps
from secrets import token_urlsafe
from typing import NotRequired, TypedDict, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from garmin_train.errors import ApplicationError, StorageError
from garmin_train.services.ports import Schedule, TrainingHistory
from garmin_train.services.programs.programs import Library
from garmin_train.services.training.coach import set_targets
from garmin_train.services.training.training import (
    Prescription,
    prescription,
    upcoming_workout,
)
from garmin_train.services.workspace import Message, Workspace


class _PlannedExercise(TypedDict):
    name: str
    sets: int
    rep_range: tuple[int, int] | None
    targets_reps_kg: NotRequired[list[tuple[int | None, float | None]]]
    kg: NotRequired[float | None]
    reason: NotRequired[str]


class _NextWorkout(TypedDict):
    date: str
    confirmed: bool
    error: NotRequired[str]
    program: NotRequired[str]
    exercises: NotRequired[list[_PlannedExercise]]


class _JournalSet(TypedDict):
    exercise: str
    reps: float | None
    kg: float | None


class _JournalWorkout(TypedDict):
    date: str
    program: str
    sets: list[_JournalSet]


def _planned_exercises(workout: Prescription) -> Iterator[_PlannedExercise]:
    for exercise, rec in workout.pairs():
        item: _PlannedExercise = {"name": rec.name, "sets": rec.sets, "rep_range": rec.rep_range}
        if exercise.measurements or rec.set_weights:
            item["targets_reps_kg"] = set_targets(exercise, rec)
        else:
            item["kg"] = rec.weight_kg
        if not exercise.measurements:
            item["reason"] = rec.reason
        yield item


def chat_plan(calendar: Schedule, library: Library, journal: TrainingHistory, today: date) -> str:
    upcoming, confirmed = upcoming_workout(calendar, library, journal, today)
    next_workout: _NextWorkout | None = None
    if upcoming:
        next_workout = {"date": str(upcoming.day), "confirmed": confirmed}
        try:
            workout = prescription(library, journal, upcoming, today)
        except (ApplicationError, OSError, ValueError):
            next_workout["error"] = "Нет доступного расчёта нагрузки."
        else:
            next_workout["program"] = workout.title
            next_workout["exercises"] = list(_planned_exercises(workout))
    return dumps({"today": str(today), "next_workout": next_workout}, ensure_ascii=False)


class _JournalArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    date_from: date | None
    date_to: date | None
    limit: int = Field(ge=1, le=6)
    offset: int = Field(ge=0, lt=2**63)


def read_chat_journal(journal: TrainingHistory, today: date, arguments: str) -> dict[str, object]:
    error: dict[str, object] = {
        "error": "Use date_from and date_to (YYYY-MM-DD or null), limit (1–6), and offset (0 or next_offset)."
    }
    try:
        args = _JournalArguments.model_validate_json(arguments)
    except (ValidationError, UnicodeError):
        return error
    start, end = args.date_from or date.min, args.date_to or today
    if start > end:
        return error
    limit, offset = args.limit, args.offset
    workouts, has_more = journal.page(start, end, limit=limit, offset=offset)
    report: list[_JournalWorkout] = [
        {
            "date": workout["date"],
            "program": workout["program"],
            "sets": [
                {"exercise": cast(str, label), "reps": cast("float | None", reps), "kg": cast("float | None", kg)}
                for _, label, reps, kg, *_ in workout["sets"]
            ],
        }
        for workout in workouts
    ]
    return {"workouts": report, "next_offset": offset + limit if has_more else None}


def ask_coach(workspace: Workspace, key: str, history: list[Message], draft: str, today: date) -> str:
    reply = workspace.assistant.reply(
        (*history, ("user", draft)),
        chat_plan(workspace.calendar, workspace.library, workspace.journal, today),
        partial(read_chat_journal, workspace.journal, today),
    )
    key = key or token_urlsafe(16)
    storage_errors: tuple[type[Exception], ...] = (OSError, *workspace.journal.errors)
    try:
        workspace.assistant.save_turn(key, draft, reply)
    except storage_errors as exc:
        raise StorageError("Could not save the chat locally. Your message was not added to the chat.") from exc
    return key
