from dataclasses import dataclass
from datetime import date, timedelta
from typing import Annotated

from fastapi import Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BeforeValidator, Field, TypeAdapter, ValidationError

from garmin_train.errors import ConflictError, InputError
from garmin_train.handlers.web.common import (
    flash,
    parse_activity,
    parse_day,
    render,
    render_error,
    url_for,
)
from garmin_train.handlers.web.constants.calendar import SHORT_DAY_NAMES
from garmin_train.handlers.web.dependencies import (
    CalendarDep,
    Fields,
    JournalDep,
    LibraryDep,
    WorkspaceDep,
)
from garmin_train.models.calendar import week_start
from garmin_train.models.program import Exercises
from garmin_train.services.planning import calendar as planning
from garmin_train.services.planning.calendar import schedule_programs
from garmin_train.services.planning.week import (
    Week,
    save_assignments,
    summarize_week,
    week_days,
)
from garmin_train.services.training import training
from garmin_train.services.training.coach import goal_options
from garmin_train.services.training.history import highlight_weights, workout_summaries

type _Integer = Annotated[int, BeforeValidator(int)]
type _PositiveKg = Annotated[float, BeforeValidator(float), Field(gt=0, allow_inf_nan=False)]

_GOAL: TypeAdapter[tuple[float, int]] = TypeAdapter(tuple[_PositiveKg, Annotated[_Integer, Field(gt=0)]])
_WEIGHT_STEP: TypeAdapter[float] = TypeAdapter(_PositiveKg)


@dataclass(frozen=True)
class _Highlight:
    exercise: str
    first: date
    last: date
    initial: float
    weight: float
    points: list[tuple[float, float]]


def _highlight(result: tuple[str, dict[date, float]] | None) -> _Highlight | None:
    if result is None:
        return None
    name, daily = result
    first, last = next(iter(daily)), next(reversed(daily))
    points = []
    span = (last - first).days
    if span:
        low, high = min(daily.values()), max(daily.values())
        for day, value in daily.items():
            x = 6 + 288 * (day - first).days / span
            y = 88 - 78 * (value - low) / (high - low) if high != low else 49
            points.append((round(x, 2), round(y, 2)))
    return _Highlight(name, first, last, daily[first], daily[last], points)


def _goals(form: Fields, exercises: Exercises) -> dict[str, tuple[float, int]]:
    options = goal_options(exercises)
    goals = {}
    for number in range(1, len(exercises) + 1):
        weight = form.get(f"kg-{number}", "").strip()
        reps = form.get(f"reps-{number}", "").strip()
        if not weight and not reps:
            continue
        if number not in options:
            raise InputError("Нельзя задать цель для разминки или неоднозначного упражнения.")
        try:
            goals[options[number]] = _GOAL.validate_python((weight.replace(",", "."), reps))
        except ValidationError:
            raise InputError(f"{options[number]}: укажи положительный вес и целое число повторов.") from None
    return goals


def home(request: Request, workspace: WorkspaceDep) -> Response:
    if "week" in request.query_params or "day" in request.query_params:
        return index(request, workspace.calendar, workspace.library, workspace.journal)
    today = date.today()
    monday = week_start(today)
    scheduled = workspace.calendar.week(monday)
    history = workspace.journal.workouts(date.min, today)
    recent = history[:5]
    summaries = workout_summaries(recent, workspace.calendar, workspace.library, workspace.journal, history=history)
    summary = summarize_week(monday, scheduled, history)
    recorded = recent[0] if recent and recent[0]["date"] == str(today) else None
    focus, confirmed = training.upcoming_workout(workspace.calendar, workspace.library, workspace.journal, today)
    workout = training.prescription(workspace.library, workspace.journal, focus, today, logs=history) if focus else None
    since = today - timedelta(days=89)
    status = workspace.settings.sync_status()
    return render(
        request, "home.html",
        monday=monday,
        days=week_days(monday),
        short_days=SHORT_DAY_NAMES,
        logged_days=summary.logged_days,
        scheduled=summary.scheduled,
        completed=summary.completed,
        sessions=summary.sessions,
        volume=summary.volume,
        today=today,
        focus=focus,
        confirmed=confirmed,
        workout=workout,
        advice=training.advice_for(workout),
        recorded=recorded,
        recent=recent[1:] if recorded else recent,
        summaries=summaries,
        highlight=_highlight(highlight_weights(history, workspace.journal, since, today)),
        since=since,
        status=status,
        connected=workspace.garmin.connected(),
    )


def index(request: Request, calendar: CalendarDep, library: LibraryDep, journal: JournalDep) -> Response:
    reference = parse_day(value) if (value := request.query_params.get("week")) else None
    week = Week(calendar, library, journal, reference, date.today())
    filename = request.query_params.get("program")
    editing = filename is not None or (week.editable and request.query_params.get("edit") == "1")
    draft = None
    programs: dict[str, str] = {}
    scheduled: dict[date, tuple[str, bool]] = {}
    if editing:
        programs, program = schedule_programs(calendar, library, week.slots, filename)
        if filename is not None:
            draft = week.draft(program)
    elif week.slots:
        if week.confirmed:
            scheduled = calendar.scheduled_workouts(week.monday, week.days[-1])
        else:
            _, programs = planning.calendar_defaults(calendar, library)
    completion = week.completion_options(editing)
    selected = request.query_params.get("day")
    requested = draft or (week.by_day.get(parse_day(selected)) if selected else None)
    focus, proposed = week.focus(requested)
    workout = None
    targets = {}
    coach_error = None
    if focus:
        try:
            workout = week.coach(focus)
            targets = {
                i: values for i in range(len(workout.recommendations)) if (values := workout.targets(i)) is not None
            }
        except (OSError, ValueError) as exc:
            coach_error = str(exc)
    return render(
        request, "week.html",
        monday=week.monday,
        today=week.today,
        days=week.days,
        previous=week.monday - timedelta(days=7),
        following=week.monday + timedelta(days=7),
        confirmed=week.confirmed,
        by_day=week.by_day,
        recorded=week.recorded,
        editable=week.editable,
        week_version=week.version,
        suggested=completion.suggested,
        workouts=completion.workouts,
        workout=workout,
        title=workout.title if workout else None,
        steps=workout.steps if workout else {},
        recommendations=workout.recommendations if workout else [],
        goal_names=workout.goal_names() if workout else {},
        targets=targets,
        coach_error=coach_error,
        scheduled=scheduled,
        programs=programs,
        focus=focus,
        requested=requested,
        focus_proposed=proposed,
        editing=editing,
        draft=draft,
        saved_activity=request.session.pop("saved_activity", None),
    )


def save_week(request: Request, form: Fields, calendar: CalendarDep, library: LibraryDep) -> Response:
    monday = week_start(parse_day(form.get("week", "")))
    selected = {day: form.get(day.isoformat(), "") for day in week_days(monday)}
    try:
        save_assignments(calendar, library, monday, selected, version=form.get("week_version", ""))
    except ConflictError as exc:
        return render_error(request, exc, calendar_url=url_for(request, "index", week=monday))
    flash(request, "Расписание сохранено.", "success")
    return RedirectResponse(url_for(request, "index", week=monday), 303)


def link_workout(request: Request, form: Fields, calendar: CalendarDep, journal: JournalDep) -> Response:
    planned = parse_day(form.get("day", ""))
    activity = parse_activity(form.get("activity", ""), "Выбери тренировку Garmin из списка.")
    try:
        planning.link_activity(calendar, journal, planned, activity, version=form.get("link_version", ""))
    except ConflictError as exc:
        return render_error(request, exc, calendar_url=url_for(request, "index", week=planned))
    flash(request, "Тренировка отмечена выполненной.", "success")
    return RedirectResponse(url_for(request, "index", week=week_start(planned)), 303)


def _planned_exercises(calendar: CalendarDep, library: LibraryDep, form: Fields) -> tuple[date, str, Exercises]:
    day = parse_day(form.get("day", ""))
    reference = form.get("program", "")
    return day, reference, training.planned_exercises(calendar, library, day, reference, date.today())


def save_coach_plan(
    request: Request, form: Fields, calendar: CalendarDep, library: LibraryDep, journal: JournalDep
) -> Response:
    day, reference, exercises = _planned_exercises(calendar, library, form)
    goals = _goals(form, exercises)
    start = form.get("cycle_start")
    deload = form.get("deload_week")
    try:
        cycle_start = parse_day(start) if start else None
        deload_week = parse_day(deload) if deload else None
    except InputError:
        raise InputError("Выбери дату цикла или разгрузки с 2000 по 9998 год.") from None
    training.save_goals(journal, reference, goals, cycle_start, deload_week)
    flash(request, "Цели и цикл программы сохранены.", "success")
    return RedirectResponse(url_for(request, "index", week=week_start(day), day=day, _anchor="workout"), 303)


def save_steps(
    request: Request, form: Fields, calendar: CalendarDep, library: LibraryDep, journal: JournalDep
) -> Response:
    day, reference, exercises = _planned_exercises(calendar, library, form)
    weights = {}
    for number, exercise in enumerate(exercises, 1):
        value = form.get(str(number), "").strip()
        if not value:
            continue
        try:
            weights[exercise.name] = _WEIGHT_STEP.validate_python(value.replace(",", "."))
        except ValidationError:
            raise InputError("Шаг веса должен быть положительным числом в килограммах.") from None
    journal.save_weight_steps(reference, weights)
    flash(request, "Шаги веса сохранены для этой программы.", "success")
    return RedirectResponse(url_for(request, "index", week=week_start(day), day=day, _anchor="workout"), 303)
