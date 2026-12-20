from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import date
from typing import cast

from garmin_train.models.exercise import Catalog
from garmin_train.models.progress import DayProgress, ExerciseSession, HistoryRow
from garmin_train.models.review import WorkoutSummary
from garmin_train.models.workout import WorkoutLog
from garmin_train.services.planning.calendar import review_plans_for
from garmin_train.services.ports import Journal, Schedule
from garmin_train.services.programs.catalog import format_code
from garmin_train.services.programs.programs import Library
from garmin_train.services.training import progress
from garmin_train.services.workouts.review import summarize_workouts


def exercise_progress(journal: Journal, exercise: str, start: date, end: date) -> list[DayProgress]:
    catalog = journal.catalog()
    code = progress.resolve_exercise(exercise, catalog, journal.read_aliases)
    sessions = progress.exercise_sessions(
        journal.workouts(start, end), exercise, catalog=catalog, start=start, end=end, code=code
    )
    return progress.exercise_progress(sessions)


def workout_summaries(
    logs: Sequence[WorkoutLog],
    calendar: Schedule,
    library: Library,
    journal: Journal,
    *,
    history: Sequence[WorkoutLog] | None = None,
) -> dict[int, WorkoutSummary]:
    days = {log["activity_id"]: date.fromisoformat(log["date"]) for log in logs if log["sets"]}
    if history is None:
        history = journal.workouts(date.min, max(days.values())) if days else []
    return summarize_workouts(logs, history, review_plans_for(calendar, library, days), journal.catalog())


def recent_exercise_names(log: WorkoutLog, catalog: Catalog, limit: int) -> list[str]:
    names: list[str] = []
    for row in log["sets"]:
        label = cast(str, row[1] or "")
        if not label or label.upper() == "UNKNOWN":
            continue
        name = catalog.get(label, {}).get("name_ru") or label
        if name in names:
            continue
        names.append(name)
        if len(names) == limit:
            break
    return names


def exercise_choices(workouts: list[WorkoutLog], catalog: Catalog) -> dict[str, str]:
    choices: dict[str, str] = {}
    for log in workouts:
        keys = log.get("label_keys") if "note_only" in log else None
        for i, row in enumerate(log["sets"]):
            label = cast(str, row[1] or "").strip()
            if not label or label.upper() == "UNKNOWN":
                continue
            # A renamed label may describe several distinct Garmin variants.
            if keys and label not in catalog and (key := keys[i]) and row[0] not in log["note_only"]:
                code = format_code(cast(Sequence[str | None], key[2:]))
                if "/" in code and code in catalog:
                    choices[code] = catalog[code]["name_ru"] or code
            if label not in choices:
                choices[label] = catalog.get(label, {}).get("name_ru") or label
    return choices


def _daily_maxima(sessions: Sequence[ExerciseSession]) -> tuple[dict[date, float], dict[date, int]]:
    weights: dict[date, float] = {}
    reps: dict[date, int] = {}
    for session in sessions:
        for count, weight in session.measurements:
            if weight is not None and (session.day not in weights or weight > weights[session.day]):
                weights[session.day] = weight
            if count is not None and (session.day not in reps or count > reps[session.day]):
                reps[session.day] = count
    return weights, reps


def exercise_history(
    workouts: list[WorkoutLog], journal: Journal, exercise: str, start: date, end: date
) -> list[HistoryRow]:
    catalog = journal.catalog()
    code = progress.resolve_exercise(exercise, catalog, journal.read_aliases)
    sessions = progress.exercise_sessions(workouts, exercise, catalog=catalog, start=start, end=end, code=code)
    days = progress.exercise_progress(sessions)
    if not days:
        return []

    weights, reps = _daily_maxima(sessions)
    by_day: defaultdict[str, list[WorkoutLog]] = defaultdict(list)
    for log in workouts:
        by_day[log["date"]].append(log)
    history: list[HistoryRow] = []
    for day in days:
        matches = by_day[day.day.isoformat()]
        if len(matches) > 1:
            matches = [
                log
                for log in matches
                if progress.exercise_sessions((log,), exercise, catalog=catalog, start=day.day, end=day.day, code=code)
            ]
        history.append(
            {
                "day": day.day,
                "workouts": matches,
                "weight": weights.get(day.day),
                "reps": reps.get(day.day),
                "volume": day.volume_kg,
                "partial": day.partial_volume,
            }
        )
    return history


def highlight_weights(
    history: list[WorkoutLog], journal: Journal, start: date, today: date
) -> tuple[str, dict[date, float]] | None:
    # Prefer an exercise with several recorded workouts, not the most sets in one session.
    counts: Counter[str] = Counter()
    since = start.isoformat()
    for log in history:
        if log["date"] < since:
            break
        names = dict.fromkeys(
            name for _, name, _, weight, _ in log["sets"]
            if isinstance(name, str) and name.strip() and name.upper() != "UNKNOWN" and weight is not None
        )
        counts.update(names.keys())
    if not counts:
        return None
    name = counts.most_common(1)[0][0]
    catalog = journal.catalog()
    try:
        code = progress.resolve_exercise(name, catalog, journal.read_aliases)
        sessions = progress.exercise_sessions(history, name, catalog=catalog, start=start, end=today, code=code)
    except ValueError:
        return None  # Ambiguous labels must not be combined on one chart.
    daily: dict[date, float] = {}
    for entry in sessions:
        for _, weight in entry.measurements:
            if weight is not None:
                daily[entry.day] = max(daily.get(entry.day, 0), weight)
    if not daily:
        return None
    return name, daily
