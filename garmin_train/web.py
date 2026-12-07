from collections import defaultdict
from datetime import date, timedelta
from math import isfinite
from secrets import compare_digest, token_urlsafe
from sqlite3 import Error as SQLiteError

import click
from flask import Flask, abort, flash, g, redirect, render_template, request, url_for
from werkzeug.serving import make_server

from garmin_train import coach, plan
from garmin_train.i18n import language, tr
from garmin_train.programs import load_counted_program, program_name
from garmin_train.repositories import files
from garmin_train.repositories.garmin import (
    GARMIN_ERRORS,
    ExpiredSessionError,
    GarminRepository,
)
from garmin_train.sync import sync

_DAYS = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье")
_STEPS = "coach-steps.json"


def _day(value):
    day = date.fromisoformat(value)
    if not date(2000, 1, 1) <= day < date(9999, 1, 1):
        raise ValueError("Выбери дату с 2000 по 9998 год.")
    return day


def _week_days(monday):
    return [monday + timedelta(days=offset) for offset in range(7)]


def _programs(root, slots):
    _, programs = plan.calendar_defaults(root)
    for slot in slots:
        programs.setdefault(slot.program, program_name(slot.program))
    return programs


def _saved_steps(root):
    path = root / _STEPS
    return files.read_json(path) if path.is_file() else {}


def _prescription(root, slot, today):
    title, exercises = load_counted_program(root, slot.program)
    weights = _saved_steps(root).get(slot.program, {})
    steps = {number: weights[exercise.name] for number, exercise in enumerate(exercises, 1)
             if exercise.name in weights}
    return title, coach.recommend(root, exercises, today=today, steps=steps), steps


def create_app(root):
    app = Flask(__name__)
    app.config.update(SECRET_KEY=token_urlsafe(32), TRUSTED_HOSTS=["127.0.0.1"],
                      MAX_CONTENT_LENGTH=64 * 1024, SESSION_COOKIE_SAMESITE="Strict")
    csrf = token_urlsafe(32)
    app.jinja_env.globals.update(csrf=csrf, day_names=_DAYS)
    app.jinja_env.filters["kg"] = lambda value: f"{value:g}".replace(".", ",")

    @app.before_request
    def local_request():
        g.language_token = language.set("ru")
        if request.method == "POST" and not compare_digest(request.form.get("csrf", "").encode(), csrf.encode()):
            abort(403)

    @app.teardown_request
    def reset_language(_error):
        if (token := g.pop("language_token", None)) is not None:
            language.reset(token)

    @app.after_request
    def protect_local_data(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.errorhandler(ValueError)
    def invalid(error):
        return render_template("error.html", message=str(error)), 400

    @app.errorhandler(OSError)
    @app.errorhandler(SQLiteError)
    def storage_error(error):
        return render_template("error.html", message=f"Не удалось открыть локальные данные: {error}"), 503

    @app.get("/")
    def index():
        today = date.today()
        reference = _day(value) if (value := request.args.get("week")) else None
        monday, confirmed, slots = plan.calendar_view(root, reference, today)
        days = _week_days(monday)
        recorded = defaultdict(list)
        if monday <= today:
            for day, name in files.workout_titles(root, monday, min(days[-1], today)):
                recorded[date.fromisoformat(day)].append(name)
        if not confirmed:
            slots = tuple(slot for slot in slots if slot.day >= today and slot.day not in recorded)
        programs = _programs(root, slots)
        by_day = {slot.day: slot for slot in slots}
        suggested = plan.completion_suggestions(root, monday) if confirmed else {}
        workouts = []
        if confirmed and any(slot.activity_id is None and slot.day <= today for slot in slots):
            workouts = plan.unlinked_workouts(root, monday - timedelta(days=7), min(today, monday + timedelta(days=13)))
        workouts = [(log["activity_id"], date.fromisoformat(log["date"]), log["program"]) for log in workouts]

        selected = request.args.get("day")
        requested = by_day.get(_day(selected)) if selected else None
        focus = requested or next((slot for slot in slots if slot.day >= today and slot.activity_id is None), None)
        focus_proposed = bool(focus and not confirmed)
        show_upcoming = days[-1] >= today and (focus is None or (focus_proposed and not requested))
        if show_upcoming and (upcoming := plan.next_slot(root, today)):
            focus, focus_proposed = upcoming, False
        title, recommendations, steps, coach_error = None, [], {}, None
        if focus:
            try:
                title, recommendations, steps = _prescription(root, focus, today)
            except (OSError, ValueError) as exc:
                coach_error = str(exc)
        return render_template(
            "week.html", monday=monday, days=days, today=today, confirmed=confirmed,
            previous=monday - timedelta(days=7), following=monday + timedelta(days=7), by_day=by_day,
            programs=programs, suggested=suggested, workouts=workouts, focus=focus, title=title,
            recommendations=recommendations, steps=steps, coach_error=coach_error, requested=requested,
            focus_proposed=focus_proposed,
            recorded=recorded, editable=confirmed or any(day >= today and day not in recorded for day in days),
        )

    @app.post("/week")
    def save_week():
        monday = plan.week_start(_day(request.form.get("week", "")))
        slots = plan.week(root, monday)
        programs = _programs(root, slots)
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
        plan.save_week(root, monday, assignments)
        flash("Расписание сохранено.", "success")
        return redirect(url_for("index", week=monday), 303)

    @app.post("/link")
    def link_workout():
        planned = _day(request.form.get("day", ""))
        try:
            activity = int(request.form.get("activity", ""))
        except ValueError as exc:
            raise ValueError("Выбери тренировку Garmin из списка.") from exc
        plan.link_activity(root, planned, activity)
        flash("Тренировка отмечена выполненной.", "success")
        return redirect(url_for("index", week=plan.week_start(planned)), 303)

    @app.post("/sync")
    def sync_garmin():
        monday = plan.week_start(_day(request.form.get("week", "")))
        try:
            repository = GarminRepository.resume(root)
        except ExpiredSessionError:
            repository = None
        except GARMIN_ERRORS:
            flash("Не удалось подключиться к Garmin. Проверь соединение и повтори.", "error")
            return redirect(url_for("index", week=monday), 303)
        if repository is None:
            flash("Войди в Garmin через uv run app.py --lang ru activities, затем повтори синхронизацию здесь.", "error")
        else:
            today = date.today()
            end = min(today, monday + timedelta(days=6))
            report = sync(root, repository, end - timedelta(days=13), end)
            if report.failures or report.search_error:
                flash(f"Синхронизация неполная: в журнале обновлено {report.with_sets + report.no_sets}, "
                      f"ошибок загрузки — {len(report.failures) + bool(report.search_error)}. Повтори позже.", "error")
            else:
                flash(f"Тренировок сверено с Garmin: {report.total}.", "success")
        return redirect(url_for("index", week=monday), 303)

    @app.post("/steps")
    def save_steps():
        day = _day(request.form.get("day", ""))
        reference = request.form.get("program", "")
        monday, _, slots = plan.calendar_view(root, day, date.today())
        if plan.Slot(day, reference) not in slots:
            raise ValueError("Эта тренировка больше не запланирована. Открой календарь заново.")
        _, exercises = load_counted_program(root, reference)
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
        with files._lock(root / ".coach-steps.lock"):
            stored = _saved_steps(root)
            stored[reference] = weights
            files.write_json(root / _STEPS, stored)
        flash("Шаги веса сохранены для этой программы.", "success")
        return redirect(url_for("index", week=monday, day=day, _anchor="workout"), 303)

    return app


def serve(root, port):
    with make_server("127.0.0.1", port, create_app(root), threaded=True) as server:
        click.echo(tr("Open {url} in your browser. Press Ctrl+C to stop.", url=f"http://127.0.0.1:{port}/"))
        server.serve_forever()
