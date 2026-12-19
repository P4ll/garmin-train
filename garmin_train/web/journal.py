from collections import defaultdict
from collections.abc import Sequence
from datetime import date
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from typing import Literal, NotRequired, TypedDict, cast

from flask import Flask, abort, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue

from garmin_train.application.review import (
    WorkoutSummary,
    review_workout,
    summarize_workouts,
)
from garmin_train.domain import progress
from garmin_train.domain.activity import valid_activity_id
from garmin_train.domain.catalog import Catalog, format_code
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
    points: list[tuple[float, float, _HistoryRow]]
    top: NotRequired[float]
    bottom: NotRequired[float]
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


def workout_summaries(
    logs: Sequence[WorkoutLog],
    calendar: Calendar,
    journal: Journal,
    *,
    history: Sequence[WorkoutLog] | None = None,
) -> dict[int, WorkoutSummary]:
    days = {log["activity_id"]: date.fromisoformat(log["date"]) for log in logs if log["sets"]}
    if history is None:
        history = calendar.workouts(date.min, max(days.values())) if days else []
    return summarize_workouts(logs, history, calendar.review_plans_for(days), journal.catalog())


def _exercise_choices(workouts: list[WorkoutLog], catalog: Catalog) -> dict[str, str]:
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


def _history(
    workouts: list[WorkoutLog], journal: Journal, exercise: str, start: date, end: date
) -> list[_HistoryRow]:
    catalog = journal.catalog()
    code = progress.resolve_exercise(exercise, catalog, journal.read_aliases)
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
    top = max((value for row in history if (value := row[metric]) is not None), default=None)
    if top is None:
        return {"metric": metric, "label": label, "points": []}
    bottom = min(value for row in history if (value := row[metric]) is not None)
    if bottom == top:
        bottom, top = 0, top or 1
    first, last = history[0]["day"], history[-1]["day"]
    span = (last - first).days
    points, commands = [], []
    pen = "M"
    for row in history:
        value = row[metric]
        if value is None:
            pen = "M"
            continue
        x = round(1000 * (row["day"] - first).days / span, 2) if span else 500
        y = round(200 * (top - value) / (top - bottom), 2)
        points.append((x, y, row))
        commands.append(f"{pen}{x},{y}")
        pen = "L"
    return {
        "metric": metric,
        "label": label,
        "top": top,
        "bottom": bottom,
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
        has_more = len(logs) > PAGE_SIZE
        if has_more:
            logs.pop()
        summaries = workout_summaries(logs, calendar, journal_store)
        catalog = journal_store.catalog()
        entries = []
        for log in logs:
            names: list[str] = []
            for row in log["sets"]:
                label = cast(str, row[1] or "")
                if label and label.upper() != "UNKNOWN":
                    name = catalog.get(label, {}).get("name_ru") or label
                    if name not in names:
                        names.append(name)
                        if len(names) == 3:
                            break
            entries.append((log, names, summaries[log["activity_id"]]))
        return render_template("journal.html", filters=filters, entries=entries, page=page, has_more=has_more)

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
        workouts = calendar.workouts(date.min, date.max)
        choices = _exercise_choices(workouts, journal_store.catalog())
        automatic = not filters["exercise"]
        try:
            start, end = _dates(filters["date_from"], filters["date_to"])
            if automatic and choices:
                filters["exercise"] = next(iter(choices))
            history = _history(workouts, journal_store, filters["exercise"], start, end) if filters["exercise"] else []
        except ValueError as error:
            if automatic and filters["exercise"]:
                # A non-unique recent name isn't a bad user query.
                filters["exercise"] = ""
                return render_template("progress.html", filters=filters, choices=choices)
            return render_template("progress.html", filters=filters, choices=choices, error=str(error)), 400
        charts = [_chart(history, cast(_Metric, metric), label) for metric, label in METRICS] if history else []
        selected = next((chart["metric"] for chart in charts if chart["points"]), "weight")
        return render_template(
            "progress.html", filters=filters, choices=choices, history=reversed(history), charts=charts,
            metrics=METRICS, selected=selected,
        )
