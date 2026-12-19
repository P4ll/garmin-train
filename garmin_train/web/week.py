from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from math import isfinite
from pathlib import Path

from flask import Flask, flash, redirect, render_template, request, session, url_for
from flask.typing import ResponseReturnValue

from garmin_train.application import plan
from garmin_train.application.training import prescription, upcoming_workout
from garmin_train.domain import progress, trends
from garmin_train.domain.coach import Recommendation, goal_options, set_targets
from garmin_train.domain.cycle import CoachPlan
from garmin_train.domain.plan import Slot, week_start
from garmin_train.domain.programs import Exercise, program_name
from garmin_train.domain.workout import WorkoutLog
from garmin_train.repositories import files, preferences
from garmin_train.repositories.calendar import Calendar
from garmin_train.repositories.constants.garmin import TOKEN_FILE
from garmin_train.repositories.cycle import save_plan
from garmin_train.repositories.journal import Journal
from garmin_train.repositories.programs import user_programs
from garmin_train.web.common import parse_day
from garmin_train.web.constants.calendar import SHORT_DAY_NAMES
from garmin_train.web.journal import workout_summaries


@dataclass(frozen=True)
class _Highlight:
    exercise: str
    first: date
    last: date
    initial: float
    weight: float
    points: list[tuple[float, float]]


def _highlight(
    history: list[WorkoutLog], journal: Journal, start: date, today: date
) -> _Highlight | None:
    # Prefer an exercise with several recorded workouts, not the most sets in one session.
    counts: Counter[str] = Counter()
    since = start.isoformat()
    for log in history:
        if log["date"] < since:
            break
        names = dict.fromkeys(
            name for _, name, _, weight, _ in log["sets"]
            if isinstance(name, str) and name.strip() and name.upper() != "UNKNOWN" and weight is not None
        )
        counts.update(names.keys())
    if not counts:
        return None
    name = counts.most_common(1)[0][0]
    catalog = journal.catalog()
    try:
        code = progress.resolve_exercise(name, catalog, journal.read_aliases)
        sessions = progress.exercise_sessions(history, name, catalog=catalog, start=start, end=today, code=code)
    except ValueError:
        return None  # Ambiguous labels must not be combined on one chart.
    daily: dict[date, float] = {}
    for entry in sessions:
        for _, weight in entry.measurements:
            if weight is not None:
                daily[entry.day] = max(daily.get(entry.day, 0), weight)
    if not daily:
        return None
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


def _programs(
    root: Path, calendar: Calendar, slots: tuple[Slot, ...], filename: str | None = None
) -> tuple[dict[str, str], str | None]:
    _, programs = plan.calendar_defaults(calendar)
    selected = None
    for name, path in (files.program_template_paths() | user_programs(root)).items():
        reference = path.stem if path.suffix == ".txt" else str(path)
        if reference not in programs:
            try:
                programs[reference] = calendar.load_program(reference)[0]
            except (OSError, ValueError):
                continue  # Only readable templates with set counts can be scheduled.
        if name == filename:
            selected = reference
    for slot in slots:
        programs.setdefault(slot.program, program_name(slot.program))
    return programs, selected


def register(app: Flask, root: Path, calendar: Calendar, journal: Journal) -> None:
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
        volume = sum(trends.volume(log)[0] or 0 for log in week_logs)
        recorded = recent[0] if recent and recent[0]["date"] == str(today) else None
        focus, confirmed = upcoming_workout(calendar, today)
        workout = prescription(calendar, journal, focus, today, logs=history) if focus else None
        advice = []
        if workout:
            reasons: set[str] = set()
            for exercise, rec in workout.pairs():
                if not rec.rep_range or exercise.measurements:
                    continue
                if rec.weight_kg is None and not rec.set_weights:
                    if rec.reason in reasons:
                        continue
                    reasons.add(rec.reason)
                advice.append(rec)
            advice.sort(key=lambda rec: rec.weight_kg is None and not rec.set_weights)
        since = today - timedelta(days=89)
        status = preferences.sync_status(root)
        return render_template(
            "home.html",
            today=today,
            monday=monday,
            focus=focus,
            confirmed=confirmed,
            workout=workout,
            advice=advice[:3],
            recorded=recorded,
            recent=recent[1:] if recorded else recent,
            summaries=summaries,
            highlight=_highlight(history, journal, since, today),
            since=since,
            days=_week_days(monday),
            short_days=SHORT_DAY_NAMES,
            logged_days={log["date"] for log in week_logs},
            scheduled={slot.day: slot for slot in scheduled},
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
        by_day = {slot.day: slot for slot in slots}
        filename = request.args.get("program")
        editable = confirmed or any(day >= today and day not in recorded for day in days)
        editing = filename is not None or (editable and request.args.get("edit") == "1")
        draft = None
        programs: dict[str, str] = {}
        scheduled: dict[date, tuple[str, bool]] = {}
        if editing:
            programs, program = _programs(root, calendar, slots, filename)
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
            scheduled=scheduled,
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
            editable=editable,
            editing=editing,
            draft=draft,
            saved_activity=session.pop("saved_activity", None),
        )

    @app.post("/week")
    def save_week() -> ResponseReturnValue:
        monday = week_start(parse_day(request.form.get("week", "")))
        slots = calendar.week(monday)
        programs, _ = _programs(root, calendar, slots)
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
