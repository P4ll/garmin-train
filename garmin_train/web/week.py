from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from math import isfinite

from flask import Flask, flash, redirect, render_template, request, session, url_for
from flask.typing import ResponseReturnValue

from garmin_train.application import plan, training
from garmin_train.application.history import highlight_weights, workout_summaries
from garmin_train.application.plan import Slot, week_start
from garmin_train.application.programs import schedule_programs
from garmin_train.application.workspace import Workspace
from garmin_train.web.common import parse_day
from garmin_train.web.constants.calendar import SHORT_DAY_NAMES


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


def _week_days(monday: date) -> list[date]:
    return [monday + timedelta(days=offset) for offset in range(7)]


def register(app: Flask, workspace: Workspace) -> None:
    calendar, journal = workspace.calendar, workspace.journal

    @app.get("/")
    def home() -> str:
        if "week" in request.args or "day" in request.args:
            return index()
        today = date.today()
        monday = week_start(today)
        scheduled = calendar.week(monday)
        history = calendar.workouts(date.min, today)
        recent = history[:5]
        summaries = workout_summaries(recent, calendar, journal, history=history)
        start = monday.isoformat()
        week_logs = [log for log in history if log["date"] >= start]
        volume = training.weekly_volume(week_logs)
        recorded = recent[0] if recent and recent[0]["date"] == str(today) else None
        focus, confirmed = training.upcoming_workout(calendar, today)
        workout = training.prescription(calendar, journal, focus, today, logs=history) if focus else None
        since = today - timedelta(days=89)
        status = workspace.settings.sync_status()
        return render_template(
            "home.html",
            today=today,
            monday=monday,
            focus=focus,
            confirmed=confirmed,
            workout=workout,
            advice=training.advice_for(workout),
            recorded=recorded,
            recent=recent[1:] if recorded else recent,
            summaries=summaries,
            highlight=_highlight(highlight_weights(history, journal, since, today)),
            since=since,
            days=_week_days(monday),
            short_days=SHORT_DAY_NAMES,
            logged_days={log["date"] for log in week_logs},
            scheduled={slot.day: slot for slot in scheduled},
            completed=sum(slot.activity_id is not None for slot in scheduled),
            sessions=len(week_logs),
            volume=volume,
            status=status,
            connected=workspace.garmin.connected(),
        )

    @app.get("/calendar")
    def index() -> str:
        today = date.today()
        reference = parse_day(value) if (value := request.args.get("week")) else None
        monday, confirmed, slots = plan.calendar_view(calendar, reference, today)
        days = _week_days(monday)
        recorded: defaultdict[date, list[tuple[int, str]]] = defaultdict(list)
        if monday <= today:
            for activity_id, day, name in calendar.workout_summaries(monday, min(days[-1], today)):
                recorded[date.fromisoformat(day)].append((activity_id, name))
        if not confirmed:
            slots = tuple(slot for slot in slots if slot.day >= today and slot.day not in recorded)
        by_day = {slot.day: slot for slot in slots}
        filename = request.args.get("program")
        editable = confirmed or any(day >= today and day not in recorded for day in days)
        editing = filename is not None or (editable and request.args.get("edit") == "1")
        draft = None
        programs: dict[str, str] = {}
        scheduled: dict[date, tuple[str, bool]] = {}
        if editing:
            programs, program = schedule_programs(workspace, slots, filename)
            if filename is not None:
                if program is None:
                    raise ValueError("Выбери доступную программу из библиотеки.")
                if reference is None or reference < today:
                    raise ValueError("Выбери сегодняшнюю или будущую дату.")
                previous = by_day.get(reference)
                if reference in recorded or (previous and previous.activity_id is not None):
                    raise ValueError("На этот день уже есть запись тренировки. Выбери другую дату.")
                draft = Slot(reference, program)
        elif confirmed and slots:
            scheduled = calendar.scheduled_workouts(monday, days[-1])
        elif slots:
            _, programs = plan.calendar_defaults(calendar)
        if confirmed and not editing and any(slot.activity_id is None and slot.day <= today for slot in slots):
            suggested = plan.completion_suggestions(calendar, monday, journal.catalog())
            start = monday - timedelta(days=7)
            end = min(today, monday + timedelta(days=13))
            workouts = [
                (log["activity_id"], date.fromisoformat(log["date"]), log["program"])
                for log in plan.unlinked_workouts(calendar, start, end)
            ]
        else:
            suggested = {}
            workouts = []

        selected = request.args.get("day")
        requested = draft or (by_day.get(parse_day(selected)) if selected else None)
        focus = requested or next(
            (slot for slot in slots if slot.day >= today and slot.activity_id is None), None
        )
        focus_proposed = bool(focus and not confirmed)
        show_upcoming = days[-1] >= today and (focus is None or (focus_proposed and not requested))
        if show_upcoming and (upcoming := calendar.next_slot(today)):
            focus, focus_proposed = upcoming, False
        title: str | None = None
        steps: dict[int, float] = {}
        coach_error: str | None = None
        targets = {}
        workout = None
        if focus:
            try:
                workout = training.prescription(calendar, journal, focus, today)
                title, steps = workout.title, workout.steps
                targets = {
                    i: values for i in range(len(workout.recommendations)) if (values := workout.targets(i)) is not None
                }
            except (OSError, ValueError) as exc:
                coach_error = str(exc)
        return render_template(
            "week.html",
            monday=monday,
            days=days,
            today=today,
            confirmed=confirmed,
            previous=monday - timedelta(days=7),
            following=monday + timedelta(days=7),
            by_day=by_day,
            scheduled=scheduled,
            programs=programs,
            suggested=suggested,
            workouts=workouts,
            focus=focus,
            title=title,
            recommendations=workout.recommendations if workout else [],
            targets=targets,
            workout=workout,
            goal_names=workout.goal_names() if workout else {},
            steps=steps,
            coach_error=coach_error,
            requested=requested,
            focus_proposed=focus_proposed,
            recorded=recorded,
            editable=editable,
            editing=editing,
            draft=draft,
            saved_activity=session.pop("saved_activity", None),
        )

    @app.post("/week")
    def save_week() -> ResponseReturnValue:
        monday = week_start(parse_day(request.form.get("week", "")))
        slots = calendar.week(monday)
        programs, _ = schedule_programs(workspace, slots)
        completed_days = {slot.day for slot in slots if slot.activity_id is not None}
        assignments = {}
        for day in _week_days(monday):
            program = request.form.get(day.isoformat(), "")
            if not program or day in completed_days:
                continue
            if program not in programs:
                raise ValueError("Выбери программу из списка.")
            assignments[day] = program
        if not assignments and not completed_days:
            raise ValueError("Выбери хотя бы одну тренировку, чтобы подтвердить неделю.")
        plan.save_week(calendar, monday, assignments)
        flash("Расписание сохранено.", "success")
        return redirect(url_for("index", week=monday), 303)

    @app.post("/link")
    def link_workout() -> ResponseReturnValue:
        planned = parse_day(request.form.get("day", ""))
        try:
            activity = int(request.form.get("activity", ""))
        except ValueError as exc:
            raise ValueError("Выбери тренировку Garmin из списка.") from exc
        plan.link_activity(calendar, planned, activity)
        flash("Тренировка отмечена выполненной.", "success")
        return redirect(url_for("index", week=week_start(planned)), 303)

    def planned_exercises() -> tuple[date, str, training.Exercises]:
        day = parse_day(request.form.get("day", ""))
        reference = request.form.get("program", "")
        return day, reference, training.planned_exercises(calendar, day, reference, date.today())

    @app.post("/coach/plan")
    def save_coach_plan() -> ResponseReturnValue:
        day, reference, exercises = planned_exercises()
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
        start = request.form.get("cycle_start")
        deload = request.form.get("deload_week")
        try:
            cycle_start = parse_day(start) if start else None
            deload_week = parse_day(deload) if deload else None
        except ValueError as exc:
            raise ValueError("Выбери дату цикла или разгрузки с 2000 по 9998 год.") from exc
        training.save_goals(workspace, reference, goals, cycle_start, deload_week)
        flash("Цели и цикл программы сохранены.", "success")
        return redirect(url_for("index", week=week_start(day), day=day, _anchor="workout"), 303)

    @app.post("/steps")
    def save_steps() -> ResponseReturnValue:
        day, reference, exercises = planned_exercises()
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
        journal.save_weight_steps(reference, weights)
        flash("Шаги веса сохранены для этой программы.", "success")
        return redirect(url_for("index", week=week_start(day), day=day, _anchor="workout"), 303)
