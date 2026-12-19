from dataclasses import dataclass
from datetime import date, timedelta
from math import isfinite

from flask import flash, redirect, render_template, request, session, url_for
from flask.typing import ResponseReturnValue

from garmin_train.actions import plan, training
from garmin_train.actions.history import (
    WorkoutLog,
    highlight_weights,
    workout_summaries,
)
from garmin_train.actions.plan import Slot, week_start
from garmin_train.actions.programs import schedule_programs
from garmin_train.actions.week import Week, save_assignments, week_days
from garmin_train.actions.workspace import Workspace
from garmin_train.handlers.web.common import parse_day
from garmin_train.handlers.web.constants.calendar import SHORT_DAY_NAMES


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


def _week_summary(monday: date, scheduled: tuple[Slot, ...], logs: list[WorkoutLog]) -> dict[str, object]:
    return {
        "monday": monday,
        "days": week_days(monday),
        "short_days": SHORT_DAY_NAMES,
        "logged_days": {log["date"] for log in logs},
        "scheduled": {slot.day: slot for slot in scheduled},
        "completed": sum(slot.activity_id is not None for slot in scheduled),
        "sessions": len(logs),
        "volume": training.weekly_volume(logs),
    }


def _goals(exercises: training.Exercises) -> dict[str, tuple[float, int]]:
    options = training.goal_options(exercises)
    goals = {}
    for number in range(1, len(exercises) + 1):
        weight = request.form.get(f"kg-{number}", "").strip()
        reps = request.form.get(f"reps-{number}", "").strip()
        if not weight and not reps:
            continue
        if number not in options:
            raise ValueError("Нельзя задать цель для разминки или неоднозначного упражнения.")
        try:
            kg, count = float(weight.replace(",", ".")), int(reps)
            if not isfinite(kg) or kg <= 0 or count <= 0:
                raise ValueError
        except ValueError as exc:
            raise ValueError(f"{options[number]}: укажи положительный вес и целое число повторов.") from exc
        goals[options[number]] = kg, count
    return goals


class WeekViews:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self.calendar = workspace.calendar
        self.journal = workspace.journal

    def home(self) -> str:
        if "week" in request.args or "day" in request.args:
            return self.index()
        today = date.today()
        monday = week_start(today)
        scheduled = self.calendar.week(monday)
        history = self.calendar.workouts(date.min, today)
        recent = history[:5]
        summaries = workout_summaries(recent, self.calendar, self.journal, history=history)
        start = monday.isoformat()
        week_logs = [log for log in history if log["date"] >= start]
        summary = _week_summary(monday, scheduled, week_logs)
        recorded = recent[0] if recent and recent[0]["date"] == str(today) else None
        focus, confirmed = training.upcoming_workout(self.calendar, today)
        workout = training.prescription(self.calendar, self.journal, focus, today, logs=history) if focus else None
        since = today - timedelta(days=89)
        status = self.workspace.settings.sync_status()
        return render_template(
            "home.html",
            **summary,
            today=today,
            focus=focus,
            confirmed=confirmed,
            workout=workout,
            advice=training.advice_for(workout),
            recorded=recorded,
            recent=recent[1:] if recorded else recent,
            summaries=summaries,
            highlight=_highlight(highlight_weights(history, self.journal, since, today)),
            since=since,
            status=status,
            connected=self.workspace.garmin.connected(),
        )

    def index(self) -> str:
        reference = parse_day(value) if (value := request.args.get("week")) else None
        week = Week(self.workspace, reference, date.today())
        filename = request.args.get("program")
        editing = filename is not None or (week.editable and request.args.get("edit") == "1")
        draft = None
        programs: dict[str, str] = {}
        scheduled: dict[date, tuple[str, bool]] = {}
        if editing:
            programs, program = schedule_programs(self.workspace, week.slots, filename)
            if filename is not None:
                draft = week.draft(program)
        elif week.slots:
            if week.confirmed:
                scheduled = self.calendar.scheduled_workouts(week.monday, week.days[-1])
            else:
                _, programs = plan.calendar_defaults(self.calendar)
        completion = week.completion_options(editing)
        selected = request.args.get("day")
        requested = draft or (week.by_day.get(parse_day(selected)) if selected else None)
        focus, proposed = week.focus(requested)
        return render_template(
            "week.html",
            **week.context(),
            **completion,
            **week.coach(focus),
            scheduled=scheduled,
            programs=programs,
            focus=focus,
            requested=requested,
            focus_proposed=proposed,
            editing=editing,
            draft=draft,
            saved_activity=session.pop("saved_activity", None),
        )

    def save_week(self) -> ResponseReturnValue:
        monday = week_start(parse_day(request.form.get("week", "")))
        selected = {day: request.form.get(day.isoformat(), "") for day in week_days(monday)}
        save_assignments(self.workspace, monday, selected)
        flash("Расписание сохранено.", "success")
        return redirect(url_for("index", week=monday), 303)

    def link_workout(self) -> ResponseReturnValue:
        planned = parse_day(request.form.get("day", ""))
        try:
            activity = int(request.form.get("activity", ""))
        except ValueError as exc:
            raise ValueError("Выбери тренировку Garmin из списка.") from exc
        plan.link_activity(self.calendar, planned, activity)
        flash("Тренировка отмечена выполненной.", "success")
        return redirect(url_for("index", week=week_start(planned)), 303)

    def _planned_exercises(self) -> tuple[date, str, training.Exercises]:
        day = parse_day(request.form.get("day", ""))
        reference = request.form.get("program", "")
        return day, reference, training.planned_exercises(self.calendar, day, reference, date.today())

    def save_coach_plan(self) -> ResponseReturnValue:
        day, reference, exercises = self._planned_exercises()
        goals = _goals(exercises)
        start = request.form.get("cycle_start")
        deload = request.form.get("deload_week")
        try:
            cycle_start = parse_day(start) if start else None
            deload_week = parse_day(deload) if deload else None
        except ValueError as exc:
            raise ValueError("Выбери дату цикла или разгрузки с 2000 по 9998 год.") from exc
        training.save_goals(self.workspace, reference, goals, cycle_start, deload_week)
        flash("Цели и цикл программы сохранены.", "success")
        return redirect(url_for("index", week=week_start(day), day=day, _anchor="workout"), 303)

    def save_steps(self) -> ResponseReturnValue:
        day, reference, exercises = self._planned_exercises()
        weights = {}
        for number, exercise in enumerate(exercises, 1):
            value = request.form.get(str(number), "").strip()
            if not value:
                continue
            try:
                weight = float(value.replace(",", "."))
                if not isfinite(weight) or weight <= 0:
                    raise ValueError
            except ValueError as exc:
                raise ValueError("Шаг веса должен быть положительным числом в килограммах.") from exc
            weights[exercise.name] = weight
        self.journal.save_weight_steps(reference, weights)
        flash("Шаги веса сохранены для этой программы.", "success")
        return redirect(url_for("index", week=week_start(day), day=day, _anchor="workout"), 303)
