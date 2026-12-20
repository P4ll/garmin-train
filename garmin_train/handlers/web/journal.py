from datetime import date
from itertools import groupby
from operator import itemgetter
from typing import Annotated, Literal, NotRequired, TypedDict, cast

from fastapi import HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
)

from garmin_train.handlers.web.common import render, require_activity, url_for
from garmin_train.handlers.web.constants.journal import METRICS, PAGE_SIZE
from garmin_train.handlers.web.dependencies import (
    CalendarDep,
    Fields,
    JournalDep,
    LibraryDep,
)
from garmin_train.models.progress import HistoryRow
from garmin_train.services.planning.calendar import review_plans_for
from garmin_train.services.training.history import (
    exercise_choices,
    exercise_history,
    recent_exercise_names,
    workout_summaries,
)
from garmin_train.services.workouts.review import review_workout

type _Metric = Literal["weight", "reps", "volume"]

_EFFORT_VALUES = (("RIR", tuple(step / 2 for step in range(9))), ("RPE", tuple(6 + step / 2 for step in range(9))))
_EFFORT_RIR = {
    f"{scale}:{score:g}": score if scale == "RIR" else 10 - score
    for scale, scores in _EFFORT_VALUES
    for score in scores
}
_DATE: TypeAdapter[date] = TypeAdapter(date)
_PAGE: TypeAdapter[int] = TypeAdapter(Annotated[int, BeforeValidator(int), Field(ge=1, le=(2**63 - 1) // PAGE_SIZE + 1)])


class _EffortForm(BaseModel):
    effort: str
    set_version: str = ""

    @field_validator("effort")
    @classmethod
    def _known_score(cls, value: str) -> str:
        if value and value not in _EFFORT_RIR:
            raise ValueError("Unknown effort score.")
        return value


class _Chart(TypedDict):
    metric: _Metric
    label: str
    points: list[tuple[float, float, HistoryRow]]
    top: NotRequired[float]
    bottom: NotRequired[float]
    path: NotRequired[str]
    first: NotRequired[date]
    last: NotRequired[date]


def _dates(date_from: str, date_to: str) -> tuple[date, date]:
    try:
        start = _DATE.validate_python(date_from) if date_from else date.min
        end = _DATE.validate_python(date_to) if date_to else date.max
        if (date_from and date_from != start.isoformat()) or (date_to and date_to != end.isoformat()):
            raise ValueError
    except ValueError:
        raise ValueError("Укажи даты в формате ГГГГ-ММ-ДД.") from None
    if start > end:
        raise ValueError("Дата начала не может быть позже даты окончания.")
    return start, end


def _page(request: Request) -> int:
    try:
        return _PAGE.validate_python(request.query_params.get("page", 1))
    except ValidationError:
        raise ValueError("Укажи положительный номер страницы.") from None


def _chart(history: list[HistoryRow], metric: _Metric, label: str) -> _Chart:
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


def journal(request: Request, store: JournalDep, calendar: CalendarDep, library: LibraryDep) -> Response:
    filters = {key: request.query_params.get(key, "").strip() for key in ("q", "date_from", "date_to")}
    try:
        start, end = _dates(filters["date_from"], filters["date_to"])
        page = _page(request)
    except ValueError as error:
        return render(request, "journal.html", 400, filters=filters, error=str(error))
    logs, has_more = store.page(
        start, end, search=filters["q"], limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE
    )
    summaries = workout_summaries(logs, calendar, library, store)
    catalog = store.catalog()
    entries = [
        (log, recent_exercise_names(log, catalog, limit=3), summaries[log["activity_id"]]) for log in logs
    ]
    return render(request, "journal.html", filters=filters, entries=entries, page=page, has_more=has_more)


def workout_detail(
    request: Request, store: JournalDep, calendar: CalendarDep, library: LibraryDep, activity_id: int
) -> Response:
    require_activity(activity_id)
    if (log := store.read(activity_id)) is None:
        raise HTTPException(404)
    groups = [(name, list(sets)) for name, sets in groupby(log["sets"], itemgetter(1))]
    review = None
    efforts = {}
    if groups:
        day = date.fromisoformat(log["date"])
        plans = review_plans_for(calendar, library, {activity_id: day})[activity_id]
        history = store.workouts(date.min, day)
        efforts = store.efforts(history)
        review = review_workout(log, history, plans, store, efforts)
    return render(
        request, "workout_detail.html", log=log, groups=groups, review=review, efforts=efforts,
        effort_versions=store.effort_versions(log, efforts), effort_values=_EFFORT_VALUES,
    )


def save_workout_effort(
    request: Request,
    form: Fields,
    store: JournalDep,
    activity_id: int,
    number: int,
) -> Response:
    require_activity(activity_id)
    back_url = url_for(request, "workout_detail", activity_id=activity_id, _anchor="workout-effort")
    try:
        submitted = _EffortForm.model_validate(form)
    except ValidationError:
        return render(
            request, "error.html", 400, message="Выбери оценку из списка или «Без оценки».", back_url=back_url,
        )
    if not store.save_effort(
        activity_id, number, submitted.set_version, _EFFORT_RIR.get(submitted.effort),
    ):
        return render(
            request, "error.html", 409,
            message="Подход или его оценка изменились. Открой тренировку заново.", back_url=back_url,
        )
    return RedirectResponse(url_for(request, "workout_detail", activity_id=activity_id, _anchor=f"effort-set-{number}"), 303)


def progress_view(request: Request, store: JournalDep) -> Response:
    filters = {key: request.query_params.get(key, "").strip() for key in ("exercise", "date_from", "date_to")}
    workouts = store.workouts(date.min, date.max)
    choices = exercise_choices(workouts, store.catalog())
    automatic = not filters["exercise"]
    try:
        start, end = _dates(filters["date_from"], filters["date_to"])
        if automatic and choices:
            filters["exercise"] = next(iter(choices))
        history = exercise_history(workouts, store, filters["exercise"], start, end) if filters["exercise"] else []
    except ValueError as error:
        if automatic and filters["exercise"]:
            # A non-unique recent name isn't a bad user query.
            filters["exercise"] = ""
            return render(request, "progress.html", filters=filters, choices=choices)
        return render(request, "progress.html", 400, filters=filters, choices=choices, error=str(error))
    charts = [_chart(history, cast(_Metric, metric), label) for metric, label in METRICS] if history else []
    selected = next((chart["metric"] for chart in charts if chart["points"]), "weight")
    return render(
        request, "progress.html", filters=filters, choices=choices, history=reversed(history), charts=charts,
        metrics=METRICS, selected=selected,
    )
