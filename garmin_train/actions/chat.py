from collections.abc import Iterator
from datetime import date
from functools import partial
from json import dumps, loads
from secrets import token_urlsafe
from typing import NotRequired, TypedDict, cast

from garmin_train.actions.ports import Schedule, TrainingHistory
from garmin_train.actions.training import (
    Prescription,
    prescription,
    upcoming_workout,
)
from garmin_train.actions.workspace import Library, Message, Workspace
from garmin_train.domain.coach import set_targets
from garmin_train.errors import ApplicationError, StorageError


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


def read_chat_journal(journal: TrainingHistory, today: date, arguments: str) -> dict[str, object]:
    error: dict[str, object] = {
        "error": "Use date_from and date_to (YYYY-MM-DD or null), limit (1–6), and offset (0 or next_offset)."
    }
    try:
        raw_args: object = loads(arguments)
        if not isinstance(raw_args, dict) or raw_args.keys() != {"date_from", "date_to", "limit", "offset"}:
            return error
        args = cast("dict[str, object]", raw_args)
        start = date.min if args["date_from"] is None else date.fromisoformat(cast(str, args["date_from"]))
        end = today if args["date_to"] is None else date.fromisoformat(cast(str, args["date_to"]))
    except (TypeError, ValueError):
        return error
    limit, offset = args["limit"], args["offset"]
    if (
        start > end
        or type(limit) is not int
        or not 1 <= limit <= 6
        or type(offset) is not int
        or not 0 <= offset < 2**63
    ):
        return error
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
