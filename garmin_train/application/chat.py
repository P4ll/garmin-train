from collections.abc import Iterator
from datetime import date
from json import dumps, loads

from garmin_train.application.ports import Schedule, TrainingHistory
from garmin_train.application.training import Prescription, prescription, upcoming_workout
from garmin_train.domain.coach import set_targets


def _planned_exercises(workout):
    for exercise, rec in workout.pairs():
        item = {"name": rec.name, "sets": rec.sets, "rep_range": rec.rep_range}
        if exercise.measurements:
            item["targets_reps_kg"] = set_targets(exercise, rec)
        else:
            item.update(kg=rec.weight_kg, reason=rec.reason)
        yield item


def chat_plan(calendar: Schedule, journal: TrainingHistory, today: date):
    upcoming, confirmed = upcoming_workout(calendar, today)
    next_workout = None
    if upcoming:
        next_workout = {"date": str(upcoming.day), "confirmed": confirmed}
        try:
            workout = prescription(calendar, journal, upcoming, today)
        except (OSError, ValueError):
            next_workout["error"] = "Нет доступного расчёта нагрузки."
        else:
            next_workout.update(program=workout.title, exercises=list(_planned_exercises(workout)))
    return dumps({"today": str(today), "next_workout": next_workout}, ensure_ascii=False)


def read_chat_journal(journal: TrainingHistory, today: date, arguments):
    error = {
        "error": "Use date_from and date_to (YYYY-MM-DD or null), limit (1–6), and offset (0 or next_offset)."
    }
    try:
        args = loads(arguments)
        if not isinstance(args, dict) or args.keys() != {"date_from", "date_to", "limit", "offset"}:
            return error
        start = date.min if args["date_from"] is None else date.fromisoformat(args["date_from"])
        end = today if args["date_to"] is None else date.fromisoformat(args["date_to"])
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
    return {
        "workouts": [
            {
                "date": workout["date"],
                "program": workout["program"],
                "sets": [
                    {"exercise": label, "reps": reps, "kg": kg} for _, label, reps, kg, *_ in workout["sets"]
                ],
            }
            for workout in workouts
        ],
        "next_offset": offset + limit if has_more else None,
    }
