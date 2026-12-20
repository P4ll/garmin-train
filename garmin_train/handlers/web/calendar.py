from calendar import Calendar as MonthCalendar
from calendar import monthrange
from collections import defaultdict
from datetime import date, timedelta

from fastapi import Request, Response
from fastapi.responses import RedirectResponse

from garmin_train.errors import ConflictError, InputError
from garmin_train.handlers.web.common import (
    flash,
    parse_activity,
    parse_day,
    render,
    render_error,
    url_for,
)
from garmin_train.handlers.web.constants.calendar import MONTHS, SHORT_DAY_NAMES
from garmin_train.handlers.web.dependencies import CalendarDep, Fields, JournalDep
from garmin_train.services.planning import calendar as planning


def _date(value: str) -> date:
    try:
        day = parse_day(value)
        if value == day.isoformat():
            return day
    except InputError:
        pass
    raise InputError("Choose a date from 2000 to 9998.")


def _week_url(request: Request, day: date) -> str:
    return url_for(request, "index", week=day, day=day, _anchor=f"day-{day}")


def month(request: Request, calendar: CalendarDep, journal: JournalDep) -> Response:
    today = date.today()
    selected = request.query_params.get("month")
    first = _date(f"{selected}-01") if selected is not None else today.replace(day=1)
    last = first.replace(day=monthrange(first.year, first.month)[1])
    scheduled = calendar.scheduled_workouts(first, last)
    recorded: defaultdict[date, list[tuple[int, str]]] = defaultdict(list)
    for activity_id, day, name in journal.workout_summaries(first, last):
        recorded[date.fromisoformat(day)].append((activity_id, name))
    weeks = [
        tuple(first.replace(day=day) if day else None for day in week)
        for week in MonthCalendar().monthdayscalendar(first.year, first.month)
    ]
    return render(
        request, "month.html",
        title=f"{MONTHS[first.month - 1]} {first.year}",
        weekdays=SHORT_DAY_NAMES,
        weeks=weeks,
        scheduled=scheduled,
        recorded=recorded,
        today=today,
        week=today if first <= today <= last else first,
        previous=(first - timedelta(days=1)).isoformat()[:7] if first > date(2000, 1, 1) else None,
        following=(last + timedelta(days=1)).isoformat()[:7] if last < date(9998, 12, 31) else None,
    )


def move_workout(request: Request, form: Fields, calendar: CalendarDep) -> Response:
    source = _date(form.get("day", ""))
    target = _date(form.get("target", ""))
    try:
        planning.move_slot(calendar, source, target, form.get("version", ""))
    except ConflictError as exc:
        return render_error(request, exc, calendar_url=_week_url(request, source))
    flash(request, f"Тренировка перенесена на {target:%d.%m.%Y}.", "success")
    return RedirectResponse(_week_url(request, target), 303)


def unlink_workout(request: Request, form: Fields, calendar: CalendarDep) -> Response:
    day = _date(form.get("day", ""))
    activity_id = parse_activity(form.get("activity", ""), "Выбери существующую тренировку Garmin.")
    try:
        planning.unlink_activity(calendar, day, activity_id, form.get("version", ""))
    except ConflictError as exc:
        return render_error(request, exc, calendar_url=_week_url(request, day))
    flash(request, "Отметка снята. Запись Garmin осталась в журнале.", "success")
    return RedirectResponse(_week_url(request, day), 303)
