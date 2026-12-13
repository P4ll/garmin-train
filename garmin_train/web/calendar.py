from calendar import Calendar, monthrange
from collections import defaultdict
from datetime import date, timedelta

from flask import flash, redirect, render_template, request, url_for

from garmin_train.application import plan
from garmin_train.domain.plan import CalendarConflict

_MONTHS = (
    "Январь",
    "Февраль",
    "Март",
    "Апрель",
    "Май",
    "Июнь",
    "Июль",
    "Август",
    "Сентябрь",
    "Октябрь",
    "Ноябрь",
    "Декабрь",
)
_WEEKDAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")


def _date(value):
    try:
        day = date.fromisoformat(value)
        if value == day.isoformat() and 2000 <= day.year <= 9998:
            return day
    except ValueError:
        pass
    raise ValueError("Выбери дату с 2000 по 9998 год.")


def _week_url(day):
    return url_for("index", week=day, day=day, _anchor=f"day-{day}")


def register(app, calendar):
    @app.get("/month")
    def month():
        today = date.today()
        selected = request.args.get("month")
        first = _date(f"{selected}-01") if selected is not None else today.replace(day=1)
        last = first.replace(day=monthrange(first.year, first.month)[1])
        scheduled = calendar.scheduled_workouts(first, last)
        recorded = defaultdict(list)
        for activity_id, day, name in calendar.workout_summaries(first, last):
            recorded[date.fromisoformat(day)].append((activity_id, name))
        weeks = [
            tuple(first.replace(day=day) if day else None for day in week)
            for week in Calendar().monthdayscalendar(first.year, first.month)
        ]
        return render_template(
            "month.html",
            title=f"{_MONTHS[first.month - 1]} {first.year}",
            weekdays=_WEEKDAYS,
            weeks=weeks,
            scheduled=scheduled,
            recorded=recorded,
            today=today,
            week=today if first <= today <= last else first,
            previous=(first - timedelta(days=1)).isoformat()[:7] if first > date(2000, 1, 1) else None,
            following=(last + timedelta(days=1)).isoformat()[:7] if last < date(9998, 12, 31) else None,
        )

    @app.post("/week/move")
    def move_workout():
        source = _date(request.form.get("day", ""))
        target = _date(request.form.get("target", ""))
        try:
            plan.move_slot(calendar, source, target, request.form.get("version", ""))
        except CalendarConflict as exc:
            return render_template("error.html", message=str(exc), back_url=_week_url(source)), 409
        flash(f"Тренировка перенесена на {target:%d.%m.%Y}.", "success")
        return redirect(_week_url(target), 303)

    @app.post("/week/unlink")
    def unlink_workout():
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
