from collections import defaultdict
from datetime import date, timedelta
from math import isfinite
from pathlib import Path
from typing import cast

from flask import Flask, flash, redirect, render_template, request, session, url_for
from flask.typing import ResponseReturnValue

from garmin_train.application import plan
from garmin_train.application.training import prescription, upcoming_workout
from garmin_train.domain.coach import Recommendation, goal_options, set_targets
from garmin_train.domain.cycle import CoachPlan
from garmin_train.domain.plan import Slot, week_start
from garmin_train.domain.programs import Exercise, program_name
from garmin_train.repositories import files, preferences
from garmin_train.repositories.calendar import Calendar
from garmin_train.repositories.constants.garmin import TOKEN_FILE
from garmin_train.repositories.cycle import save_plan
from garmin_train.repositories.journal import Journal
from garmin_train.repositories.programs import user_programs
from garmin_train.web.common import parse_day


def _week_days(monday: date) -> list[date]:
    return [monday + timedelta(days=offset) for offset in range(7)]


def _programs(root: Path, calendar: Calendar, slots: tuple[Slot, ...]) -> dict[str, str]:
    _, programs = plan.calendar_defaults(calendar)
    for path in user_programs(root).values():
        reference = str(path)
        programs[reference] = calendar.load_program(reference)[0]
    for slot in slots:
        programs.setdefault(slot.program, program_name(slot.program))
    return programs


def register(app: Flask, root: Path, calendar: Calendar, journal: Journal) -> None:
    @app.get("/")
    def home() -> str:
        if "week" in request.args or "day" in request.args:
            return index()
        today = date.today()
        monday = week_start(today)
        scheduled = calendar.week(monday)
        recent = files.journal_workouts(root, date.min, today, limit=5)
        week_logs = files.journal_workouts(root, monday, today)
        volume = sum(
            reps * weight
            for log in week_logs
            for _, _, raw_reps, raw_weight, _ in log["sets"]
            if (reps := cast("float | None", raw_reps))
            and reps > 0
            and (weight := cast("float | None", raw_weight)) is not None
            and weight >= 0
        )
        focus, confirmed = upcoming_workout(calendar, today)
        title, exercises = calendar.load_program(focus.program) if focus else (None, ())
        status = preferences.sync_status(root)
        return render_template(
            "home.html",
            today=today,
            monday=monday,
            focus=focus,
            confirmed=confirmed,
            title=title,
            exercises=exercises,
            recent=recent,
            scheduled=scheduled,
            completed=sum(slot.activity_id is not None for slot in scheduled),
            sessions=len(week_logs),
            volume=volume,
            status=status,
            connected=(root / TOKEN_FILE).is_file(),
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
        programs = _programs(root, calendar, slots)
        by_day = {slot.day: slot for slot in slots}
        suggested = plan.completion_suggestions(calendar, monday, journal.catalog()) if confirmed else {}
        if confirmed and any(slot.activity_id is None and slot.day <= today for slot in slots):
            start = monday - timedelta(days=7)
            end = min(today, monday + timedelta(days=13))
            workouts = [
                (log["activity_id"], date.fromisoformat(log["date"]), log["program"])
                for log in plan.unlinked_workouts(calendar, start, end)
            ]
        else:
            workouts = []

        selected = request.args.get("day")
        requested = by_day.get(parse_day(selected)) if selected else None
        focus = requested or next(
            (slot for slot in slots if slot.day >= today and slot.activity_id is None), None
        )
        focus_proposed = bool(focus and not confirmed)
        show_upcoming = days[-1] >= today and (focus is None or (focus_proposed and not requested))
        if show_upcoming and (upcoming := calendar.next_slot(today)):
            focus, focus_proposed = upcoming, False
        title: str | None = None
        recommendations: list[Recommendation] = []
        steps: dict[int, float] = {}
        coach_error: str | None = None
        targets = {}
        workout = None
        if focus:
            try:
                workout = prescription(calendar, journal, focus, today)
                title, recommendations, steps = workout.title, workout.recommendations, workout.steps
                targets = {
                    i: set_targets(exercise, rec)
                    for i, (exercise, rec) in enumerate(workout.pairs())
                    if exercise.measurements or rec.set_weights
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
            programs=programs,
            suggested=suggested,
            workouts=workouts,
            focus=focus,
            title=title,
            recommendations=recommendations,
            targets=targets,
            workout=workout,
            goal_names=goal_options(workout.exercises) if workout else {},
            steps=steps,
            coach_error=coach_error,
            requested=requested,
            focus_proposed=focus_proposed,
            recorded=recorded,
            editable=confirmed or any(day >= today and day not in recorded for day in days),
            saved_activity=session.pop("saved_activity", None),
        )

    @app.post("/week")
    def save_week() -> ResponseReturnValue:
        monday = week_start(parse_day(request.form.get("week", "")))
        slots = calendar.week(monday)
        programs = _programs(root, calendar, slots)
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

    def planned_exercises() -> tuple[date, str, list[Exercise]]:
        day = parse_day(request.form.get("day", ""))
        reference = request.form.get("program", "")
        today = date.today()
        _, _, slots = plan.calendar_view(calendar, day, today)
        if day < today or Slot(day, reference) not in slots:
            raise ValueError("Эта тренировка больше не запланирована. Открой календарь заново.")
        return day, reference, calendar.load_program(reference)[1]

    @app.post("/coach/plan")
    def save_coach_plan() -> ResponseReturnValue:
        day, reference, exercises = planned_exercises()
        options = goal_options(exercises)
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
            settings = CoachPlan(goals, parse_day(start) if start else None, parse_day(deload) if deload else None)
        except ValueError as exc:
            raise ValueError("Выбери дату цикла или разгрузки с 2000 по 9998 год.") from exc
        save_plan(root, reference, settings)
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
