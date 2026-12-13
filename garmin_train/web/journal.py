from collections import defaultdict
from datetime import date
from itertools import groupby
from operator import itemgetter

from flask import abort, render_template, request

from garmin_train.domain import progress
from garmin_train.domain.activity import valid_activity_id
from garmin_train.repositories import files
from garmin_train.repositories.journal import Journal

_PAGE_SIZE = 20
_METRICS = (
    ("weight", "Максимальный вес"),
    ("reps", "Максимум повторов"),
    ("volume", "Объём"),
)


def _dates(date_from, date_to):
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


def _page():
    try:
        page = int(request.args.get("page", 1))
        if 1 <= page <= (2**63 - 1) // _PAGE_SIZE + 1:
            return page
    except ValueError:
        pass
    raise ValueError("Укажи положительный номер страницы.")


def _history(root, exercise, start, end):
    journal = Journal(root)
    catalog = journal.catalog()
    code = progress.resolve_exercise(exercise, catalog, journal.read_aliases)
    workouts = files.journal_workouts(root, start, end)
    sessions = progress.exercise_sessions(workouts, exercise, catalog=catalog, start=start, end=end, code=code)
    days = progress.exercise_progress(sessions)
    if not days:
        return []

    weights, reps = {}, {}
    for session in sessions:
        for count, weight in session.measurements:
            if weight is not None and (session.day not in weights or weight > weights[session.day]):
                weights[session.day] = weight
            if count is not None and (session.day not in reps or count > reps[session.day]):
                reps[session.day] = count

    by_day = defaultdict(list)
    for log in workouts:
        by_day[log["date"]].append(log)
    history = []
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


def _chart(history, metric, label):
    maximum = max((row[metric] for row in history if row[metric] is not None), default=None)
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


def register(app, root):
    @app.get("/journal")
    def journal():
        filters = {key: request.args.get(key, "").strip() for key in ("q", "date_from", "date_to")}
        try:
            start, end = _dates(filters["date_from"], filters["date_to"])
            page = _page()
        except ValueError as error:
            return render_template("journal.html", filters=filters, error=str(error)), 400
        logs = files.journal_workouts(
            root, start, end, search=filters["q"], limit=_PAGE_SIZE + 1, offset=(page - 1) * _PAGE_SIZE
        )
        entries = [
            (log, list(dict.fromkeys(row[1] for row in log["sets"] if row[1]))[:3]) for log in logs[:_PAGE_SIZE]
        ]
        return render_template(
            "journal.html", filters=filters, entries=entries, page=page, has_more=len(logs) > _PAGE_SIZE
        )

    @app.get("/workouts/<int:activity_id>")
    def workout_detail(activity_id):
        if not valid_activity_id(activity_id) or (log := files.read_workout(root, activity_id)) is None:
            abort(404)
        groups = [(name, list(sets)) for name, sets in groupby(log["sets"], itemgetter(1))]
        return render_template(
            "workout_detail.html", log=log, groups=groups, previous=files.previous_workout(root, log)
        )

    @app.get("/progress")
    def progress_view():
        filters = {key: request.args.get(key, "").strip() for key in ("exercise", "date_from", "date_to")}
        try:
            start, end = _dates(filters["date_from"], filters["date_to"])
            history = _history(root, filters["exercise"], start, end) if filters["exercise"] else []
        except ValueError as error:
            return render_template("progress.html", filters=filters, error=str(error)), 400
        charts = [_chart(history, metric, label) for metric, label in _METRICS] if history else []
        return render_template(
            "progress.html", filters=filters, history=reversed(history), charts=charts, metrics=_METRICS
        )
