from calendar import Calendar as MonthCalendar
from calendar import monthrange
from collections import defaultdict
from datetime import date, timedelta

from flask import Flask, flash, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue

from garmin_train.application import plan
from garmin_train.domain.plan import CalendarConflict
from garmin_train.repositories.calendar import Calendar
from garmin_train.web.constants.calendar import MONTHS, SHORT_DAY_NAMES


def _date(value: str) -> date:
    try:
        day = date.fromisoformat(value)
        if value == day.isoformat() and 2000 <= day.year <= 9998:
            return day
    except ValueError:
        pass
    raise ValueError("Выбери дату с 2000 по 9998 год.")


def _week_url(day: date) -> str:
    return url_for("index", week=day, day=day, _anchor=f"day-{day}")


def register(app: Flask, calendar: Calendar) -> None:
    @app.get("/month")
    def month() -> str:
        today = date.today()
        selected = request.args.get("month")
        first = _date(f"{selected}-01") if selected is not None else today.replace(day=1)
        last = first.replace(day=monthrange(first.year, first.month)[1])
        scheduled = calendar.scheduled_workouts(first, last)
        recorded: defaultdict[date, list[tuple[int, str]]] = defaultdict(list)
        for activity_id, day, name in calendar.workout_summaries(first, last):
            recorded[date.fromisoformat(day)].append((activity_id, name))
        weeks = [
            tuple(first.replace(day=day) if day else None for day in week)
            for week in MonthCalendar().monthdayscalendar(first.year, first.month)
        ]
        return render_template(
            "month.html",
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

    @app.post("/week/move")
    def move_workout() -> ResponseReturnValue:
        source = _date(request.form.get("day", ""))
        target = _date(request.form.get("target", ""))
        try:
            plan.move_slot(calendar, source, target, request.form.get("version", ""))
        except CalendarConflict as exc:
            return render_template("error.html", message=str(exc), back_url=_week_url(source)), 409
        flash(f"Тренировка перенесена на {target:%d.%m.%Y}.", "success")
        return redirect(_week_url(target), 303)

    @app.post("/week/unlink")
    def unlink_workout() -> ResponseReturnValue:
        day = _date(request.form.get("day", ""))
        try:
            activity_id = int(request.form.get("activity", ""))
        except ValueError:
            raise ValueError("Выбери существующую тренировку Garmin.") from None
        try:
            plan.unlink_activity(calendar, day, activity_id, request.form.get("version", ""))
        except CalendarConflict as exc:
            return render_template("error.html", message=str(exc), back_url=_week_url(day)), 409
        flash("Отметка снята. Запись Garmin осталась в журнале.", "success")
        return redirect(_week_url(day), 303)
