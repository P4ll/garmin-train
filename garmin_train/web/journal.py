from collections import defaultdict
from datetime import date
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from typing import Literal, NotRequired, TypedDict, cast

from flask import Flask, abort, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue

from garmin_train.application.review import review_workout
from garmin_train.domain import progress
from garmin_train.domain.activity import valid_activity_id
from garmin_train.domain.workout import WorkoutLog
from garmin_train.repositories import files
from garmin_train.repositories.calendar import Calendar
from garmin_train.repositories.journal import Journal
from garmin_train.web.constants.journal import METRICS, PAGE_SIZE

type _Metric = Literal["weight", "reps", "volume"]

_EFFORT_VALUES = (("RIR", tuple(step / 2 for step in range(9))), ("RPE", tuple(6 + step / 2 for step in range(9))))
_EFFORT_RIR = {
    f"{scale}:{score:g}": score if scale == "RIR" else 10 - score
    for scale, scores in _EFFORT_VALUES
    for score in scores
}


class _HistoryRow(TypedDict):
    day: date
    workouts: list[WorkoutLog]
    weight: float | None
    reps: int | None
    volume: float | None
    partial: bool


class _Chart(TypedDict):
    metric: _Metric
    label: str
    points: list[tuple[float, float]]
    top: NotRequired[float]
    path: NotRequired[str]
    first: NotRequired[date]
    last: NotRequired[date]


def _dates(date_from: str, date_to: str) -> tuple[date, date]:
    try:
        start = date.fromisoformat(date_from) if date_from else date.min
        end = date.fromisoformat(date_to) if date_to else date.max
        if (date_from and date_from != str(start)) or (date_to and date_to != str(end)):
            raise ValueError
    except ValueError:
        raise ValueError("Укажи даты в формате ГГГГ-ММ-ДД.") from None
    if start > end:
        raise ValueError("Дата начала не может быть позже даты окончания.")
    return start, end


def _page() -> int:
    try:
        page = int(request.args.get("page", 1))
        if 1 <= page <= (2**63 - 1) // PAGE_SIZE + 1:
            return page
    except ValueError:
        pass
    raise ValueError("Укажи положительный номер страницы.")


def _history(root: Path, exercise: str, start: date, end: date) -> list[_HistoryRow]:
    journal = Journal(root)
    catalog = journal.catalog()
    code = progress.resolve_exercise(exercise, catalog, journal.read_aliases)
    workouts = files.journal_workouts(root, start, end)
    sessions = progress.exercise_sessions(workouts, exercise, catalog=catalog, start=start, end=end, code=code)
    days = progress.exercise_progress(sessions)
    if not days:
        return []

    weights: dict[date, float] = {}
    reps: dict[date, int] = {}
    for session in sessions:
        for count, weight in session.measurements:
            if weight is not None and (session.day not in weights or weight > weights[session.day]):
                weights[session.day] = weight
            if count is not None and (session.day not in reps or count > reps[session.day]):
                reps[session.day] = count

    by_day: defaultdict[str, list[WorkoutLog]] = defaultdict(list)
    for log in workouts:
        by_day[log["date"]].append(log)
    history: list[_HistoryRow] = []
    for day in days:
        matches = by_day[day.day.isoformat()]
        if len(matches) > 1:
            matches = [
                log
                for log in matches
                if progress.exercise_sessions(
                    (log,),
                    exercise,
                    catalog=catalog,
                    start=day.day,
                    end=day.day,
                    code=code,
                )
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


def _chart(history: list[_HistoryRow], metric: _Metric, label: str) -> _Chart:
    maximum = max((value for row in history if (value := row[metric]) is not None), default=None)
    if maximum is None:
        return {"metric": metric, "label": label, "points": []}
    top = maximum or 1
    first, last = history[0]["day"], history[-1]["day"]
    span = (last - first).days
    points, commands = [], []
    pen = "M"
    for row in history:
        value = row[metric]
        if value is None:
            pen = "M"
            continue
        x = round(52 + 260 * (row["day"] - first).days / span, 2) if span else 182
        y = round(108 - 92 * (value / top), 2)
        points.append((x, y))
        commands.append(f"{pen}{x},{y}")
        pen = "L"
    return {
        "metric": metric,
        "label": label,
        "top": top,
        "points": points,
        "path": " ".join(commands),
        "first": first,
        "last": last,
    }


def register(app: Flask, root: Path, calendar: Calendar, journal_store: Journal) -> None:
    @app.get("/journal")
    def journal() -> str | tuple[str, int]:
        filters = {key: request.args.get(key, "").strip() for key in ("q", "date_from", "date_to")}
        try:
            start, end = _dates(filters["date_from"], filters["date_to"])
            page = _page()
        except ValueError as error:
            return render_template("journal.html", filters=filters, error=str(error)), 400
        logs = files.journal_workouts(
            root, start, end, search=filters["q"], limit=PAGE_SIZE + 1, offset=(page - 1) * PAGE_SIZE
        )
        entries = [
            (log, list(dict.fromkeys(row[1] for row in log["sets"] if row[1]))[:3]) for log in logs[:PAGE_SIZE]
        ]
        return render_template(
            "journal.html", filters=filters, entries=entries, page=page, has_more=len(logs) > PAGE_SIZE
        )

    @app.get("/workouts/<int:activity_id>")
    def workout_detail(activity_id: int) -> str:
        if not valid_activity_id(activity_id) or (log := journal_store.read(activity_id)) is None:
            abort(404)
        groups = [(name, list(sets)) for name, sets in groupby(log["sets"], itemgetter(1))]
        review = None
        efforts = {}
        if groups:
            day = date.fromisoformat(log["date"])
            plans = calendar.review_plans(activity_id, day)
            history = calendar.workouts(date.min, day)
            efforts = journal_store.efforts(history)
            review = review_workout(log, history, plans, journal_store, efforts)
        return render_template(
            "workout_detail.html", log=log, groups=groups, review=review, efforts=efforts,
            effort_versions=journal_store.effort_versions(log, efforts), effort_values=_EFFORT_VALUES,
        )

    @app.post("/workouts/<int:activity_id>/effort/<int:number>")
    def save_workout_effort(activity_id: int, number: int) -> ResponseReturnValue:
        if not valid_activity_id(activity_id):
            abort(404)
        back_url = url_for("workout_detail", activity_id=activity_id, _anchor="workout-effort")
        score = request.form.get("effort")
        if score is None or (score and score not in _EFFORT_RIR):
            return render_template(
                "error.html", message="Выбери оценку из списка или «Без оценки».", back_url=back_url,
            ), 400
        if not journal_store.save_effort(
            activity_id, number, request.form.get("set_version", ""), _EFFORT_RIR.get(score),
        ):
            return render_template(
                "error.html", message="Подход или его оценка изменились. Открой тренировку заново.", back_url=back_url,
            ), 409
        return redirect(url_for("workout_detail", activity_id=activity_id, _anchor=f"effort-set-{number}"), 303)

    @app.get("/progress")
    def progress_view() -> str | tuple[str, int]:
        filters = {key: request.args.get(key, "").strip() for key in ("exercise", "date_from", "date_to")}
        try:
            start, end = _dates(filters["date_from"], filters["date_to"])
            history = _history(root, filters["exercise"], start, end) if filters["exercise"] else []
        except ValueError as error:
            return render_template("progress.html", filters=filters, error=str(error)), 400
        charts = [_chart(history, cast(_Metric, metric), label) for metric, label in METRICS] if history else []
        return render_template(
            "progress.html", filters=filters, history=reversed(history), charts=charts, metrics=METRICS
        )
