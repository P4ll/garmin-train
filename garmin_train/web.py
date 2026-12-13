from collections import defaultdict
from datetime import date, datetime, timedelta
from functools import partial
from json import dumps, loads
from math import isfinite
from secrets import compare_digest, token_urlsafe
from sqlite3 import Error as SQLiteError
from threading import Lock

import click
from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.serving import make_server

from garmin_train import (
    chatgpt,
    coach,
    plan,
    web_calendar,
    web_editor,
    web_gym,
    web_journal,
    web_programs,
    web_settings,
)
from garmin_train.activity import apply_program
from garmin_train.catalog import catalog_rows, normalize
from garmin_train.edit import save_recorded_edits
from garmin_train.i18n import language, tr
from garmin_train.programs import load_counted_program, program_name
from garmin_train.repositories import files
from garmin_train.repositories.garmin import (
    GARMIN_ERRORS,
    TOKEN_FILE,
    ExpiredSessionError,
    GarminRepository,
)
from garmin_train.review import restore, save_update
from garmin_train.sync import sync

_DAYS = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье")
_STEPS = "coach-steps.json"
_CHAT_MESSAGE_LIMIT = 2000
_CHAT_HISTORY_LIMIT = 12


def _day(value):
    day = date.fromisoformat(value)
    if not date(2000, 1, 1) <= day < date(9999, 1, 1):
        raise ValueError("Выбери дату с 2000 по 9998 год.")
    return day


def _week_days(monday):
    return [monday + timedelta(days=offset) for offset in range(7)]


def _programs(root, slots):
    _, programs = plan.calendar_defaults(root)
    for path in web_programs.user_programs(root).values():
        programs[str(path)] = load_counted_program(root, str(path))[0]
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
    return title, coach.recommend(root, exercises, today=today, steps=steps), steps, exercises


def _upcoming(root, today):
    upcoming = plan.next_slot(root, today)
    if upcoming is None:
        _, confirmed, slots = plan.calendar_view(root, None, today)
        recorded_today = files.workout_summaries(root, today, today)
        upcoming = next((slot for slot in slots if slot.day > today or not recorded_today), None)
    else:
        confirmed = True
    return upcoming, confirmed


def _chat_plan(root, today):
    upcoming, confirmed = _upcoming(root, today)
    next_workout = None
    if upcoming:
        next_workout = {"date": str(upcoming.day), "confirmed": confirmed}
        try:
            title, recommendations, _, exercises = _prescription(root, upcoming, today)
        except (OSError, ValueError):
            next_workout["error"] = "Нет доступного расчёта нагрузки."
        else:
            next_workout.update(program=title, exercises=[
                {"name": rec.name, "sets": rec.sets, "rep_range": rec.rep_range,
                 "targets_reps_kg": web_gym.set_targets(exercise, rec)}
                if exercise.measurements else
                {"name": rec.name, "sets": rec.sets, "rep_range": rec.rep_range, "kg": rec.weight_kg, "reason": rec.reason}
                for exercise, rec in zip(exercises, recommendations, strict=True)
            ])
    return dumps({"today": str(today), "next_workout": next_workout}, ensure_ascii=False)


def _read_chat_journal(root, today, arguments):
    error = {"error": "Use date_from and date_to (YYYY-MM-DD or null), limit (1–6), and offset (0 or next_offset)."}
    try:
        args = loads(arguments)
        if not isinstance(args, dict) or args.keys() != {"date_from", "date_to", "limit", "offset"}:
            return error
        start = date.min if args["date_from"] is None else date.fromisoformat(args["date_from"])
        end = today if args["date_to"] is None else date.fromisoformat(args["date_to"])
    except (TypeError, ValueError):
        return error
    limit, offset = args["limit"], args["offset"]
    if (start > end
            or type(limit) is not int or not 1 <= limit <= 6
            or type(offset) is not int or not 0 <= offset < 2**63):
        return error
    workouts, has_more = files.workout_page(root, start, end, limit=limit, offset=offset)
    return {
        "workouts": [
            {"date": workout["date"], "program": workout["program"], "sets": [
                {"exercise": label, "reps": reps, "kg": kg} for _, label, reps, kg, *_ in workout["sets"]
            ]}
            for workout in workouts
        ],
        "next_offset": offset + limit if has_more else None,
    }


def _garmin_repository(root):
    try:
        repository = GarminRepository.resume(root)
    except ExpiredSessionError:
        repository = None
    except GARMIN_ERRORS:
        raise ValueError("Не удалось подключиться к Garmin. Проверь соединение и повтори.") from None
    if repository is None:
        raise ValueError("Войди в Garmin в разделе «Настройки».")
    return repository


def _ensure_chat(db):
    db.execute("""CREATE TABLE IF NOT EXISTS coach_turns (
        id INTEGER PRIMARY KEY, chat TEXT NOT NULL, question TEXT NOT NULL, answer TEXT NOT NULL,
        created TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
    )""")


def create_app(root):
    app = Flask(__name__)
    app.config.update(SECRET_KEY=token_urlsafe(32), TRUSTED_HOSTS=["127.0.0.1"],
                      MAX_CONTENT_LENGTH=64 * 1024, SESSION_COOKIE_SAMESITE="Strict")
    csrf = token_urlsafe(32)
    app.jinja_env.globals.update(csrf=csrf, day_names=_DAYS)
    app.jinja_env.filters["kg"] = lambda value: f"{value:g}".replace(".", ",")
    app.jinja_env.filters["display_weight"] = lambda value: (
        f"{round(value / 0.45359237, 2) if g.settings.get('pounds') else value:g}".replace(".", ",")
    )
    web_settings.register(app, root)
    web_journal.register(app, root)
    web_calendar.register(app, root)
    web_programs.register(app, root)
    web_gym.register(app, root, _day, _prescription, _garmin_repository)
    sync_lock = Lock()
    chat_lock = Lock()

    @app.before_request
    def local_request():
        g.language_token = language.set("ru")
        if request.method == "POST" and not compare_digest(request.form.get("csrf", "").encode(), csrf.encode()):
            abort(403)
        if request.endpoint != "static":
            g.settings = web_settings.preferences(root)

    @app.context_processor
    def display_options():
        options = g.get("settings", {})
        return {"weight_unit": "фунт." if options.get("pounds") else "кг",
                "theme": options.get("theme", "auto")}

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

    @app.get("/coach/history")
    def chat_history():
        with files.training_database(root) as db:
            _ensure_chat(db)
            chats = db.execute("""
                SELECT chat, substr(question, 1, 90), created FROM coach_turns
                WHERE id IN (SELECT min(id) FROM coach_turns GROUP BY chat)
                ORDER BY id DESC
            """).fetchall()
        return render_template("chat_history.html", chats=chats)

    @app.route("/coach/chat", methods=["GET", "POST"])
    def coach_chat():
        if request.method == "POST" and request.form.get("action") == "clear":
            session.pop("chat", None)
            session.pop("attach", None)
            return redirect(url_for("coach_chat"), 303)
        key = request.form.get("chat", request.args.get("chat", session.get("chat", "")))
        chat_messages = []
        if key:
            with files.training_database(root) as db:
                _ensure_chat(db)
                for question, answer in db.execute(
                    "SELECT question, answer FROM coach_turns WHERE chat = ? ORDER BY id", (key,),
                ):
                    chat_messages.extend((("user", question), ("assistant", answer)))
            if not chat_messages:
                abort(404)
        draft = request.form.get("message", "").strip()
        attach = session.get("attach") == key if request.method == "GET" else request.form.get("context") == "1"

        def render_chat(error=None, status=200):
            return render_template("coach_chat.html", messages=chat_messages, limit=_CHAT_MESSAGE_LIMIT, chat=key,
                                   draft=draft[:_CHAT_MESSAGE_LIMIT], attach=attach, error=error), status

        if request.method == "GET":
            return render_chat()
        if not 0 < len(draft) <= _CHAT_MESSAGE_LIMIT:
            return render_chat(f"Введи вопрос до {_CHAT_MESSAGE_LIMIT} символов.", 400)
        if not chat_lock.acquire(blocking=False):
            return render_chat("Тренер ещё отвечает в другой вкладке. Повтори после ответа.", 409)
        try:
            turn = (*chat_messages[-(_CHAT_HISTORY_LIMIT - 2):], ("user", draft))
            if attach:
                today = date.today()
                reply = chatgpt.coach_reply(
                    root, turn, context=_chat_plan(root, today),
                    journal_read=partial(_read_chat_journal, root, today),
                )
            else:
                reply = chatgpt.coach_reply(root, turn)
            key = key or token_urlsafe(16)
            with files.training_database(root) as db:
                _ensure_chat(db)
                db.execute("INSERT INTO coach_turns (chat, question, answer) VALUES (?, ?, ?)", (key, draft, reply))
        except ValueError as exc:
            return render_chat(str(exc), 502)
        finally:
            chat_lock.release()
        session.update(chat=key, attach=key if attach else None)
        return redirect(url_for("coach_chat", chat=key, _anchor="chat-latest"), 303)

    @app.get("/")
    def home():
        if "week" in request.args or "day" in request.args:
            return index()
        today = date.today()
        monday = plan.week_start(today)
        scheduled = plan.week(root, monday)
        recent = files.journal_workouts(root, date.min, today, limit=5)
        week_logs = files.journal_workouts(root, monday, today)
        volume = sum(reps * weight for log in week_logs for _, _, reps, weight, _ in log["sets"]
                     if reps and reps > 0 and weight is not None and weight >= 0)
        focus, confirmed = _upcoming(root, today)
        title, exercises = load_counted_program(root, focus.program) if focus else (None, ())
        status = web_settings.sync_status(root)
        return render_template(
            "home.html", today=today, monday=monday, focus=focus, confirmed=confirmed,
            title=title, exercises=exercises, recent=recent, scheduled=scheduled,
            completed=sum(slot.activity_id is not None for slot in scheduled),
            sessions=len(week_logs), volume=volume, status=status,
            connected=(root / TOKEN_FILE).is_file(),
        )

    @app.get("/calendar")
    def index():
        today = date.today()
        reference = _day(value) if (value := request.args.get("week")) else None
        monday, confirmed, slots = plan.calendar_view(root, reference, today)
        days = _week_days(monday)
        recorded = defaultdict(list)
        if monday <= today:
            for activity_id, day, name in files.workout_summaries(root, monday, min(days[-1], today)):
                recorded[date.fromisoformat(day)].append((activity_id, name))
        if not confirmed:
            slots = tuple(slot for slot in slots if slot.day >= today and slot.day not in recorded)
        programs = _programs(root, slots)
        by_day = {slot.day: slot for slot in slots}
        suggested = plan.completion_suggestions(root, monday) if confirmed else {}
        if confirmed and any(slot.activity_id is None and slot.day <= today for slot in slots):
            start = monday - timedelta(days=7)
            end = min(today, monday + timedelta(days=13))
            workouts = [
                (log["activity_id"], date.fromisoformat(log["date"]), log["program"])
                for log in plan.unlinked_workouts(root, start, end)
            ]
        else:
            workouts = []

        selected = request.args.get("day")
        requested = by_day.get(_day(selected)) if selected else None
        focus = requested or next((slot for slot in slots if slot.day >= today and slot.activity_id is None), None)
        focus_proposed = bool(focus and not confirmed)
        show_upcoming = days[-1] >= today and (focus is None or (focus_proposed and not requested))
        if show_upcoming and (upcoming := plan.next_slot(root, today)):
            focus, focus_proposed = upcoming, False
        title, recommendations, steps, coach_error = None, [], {}, None
        targets = {}
        if focus:
            try:
                title, recommendations, steps, exercises = _prescription(root, focus, today)
                targets = {i: web_gym.set_targets(exercise, recommendations[i])
                           for i, exercise in enumerate(exercises) if exercise.measurements}
            except (OSError, ValueError) as exc:
                coach_error = str(exc)
        return render_template(
            "week.html", monday=monday, days=days, today=today, confirmed=confirmed,
            previous=monday - timedelta(days=7), following=monday + timedelta(days=7), by_day=by_day,
            programs=programs, suggested=suggested, workouts=workouts, focus=focus, title=title,
            recommendations=recommendations, targets=targets, steps=steps, coach_error=coach_error, requested=requested,
            focus_proposed=focus_proposed,
            recorded=recorded, editable=confirmed or any(day >= today and day not in recorded for day in days),
            saved_activity=session.pop("saved_activity", None),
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

    @app.get("/exercises/search")
    def search_exercises():
        query = request.args.get("q", "").strip()
        if len(query) > 200 or not normalize(query):
            return {"matches": [], "more": False}
        catalog = files.exercise_catalog()
        rows = catalog_rows(query, None, "relevance", files.read_aliases(root))
        limit = 12
        return {"matches": [
            {"name": name, "code": code, "aliases": aliases, "value": web_editor.exercise_option(code, catalog)}
            for code, name, *_, aliases in rows[:limit]
        ], "more": len(rows) > limit}

    @app.route("/workouts/<int:activity_id>/edit", methods=["GET", "POST"])
    def edit_activity(activity_id):
        if not 0 < activity_id < 2**63:
            abort(404)
        prior = files.read_workout(root, activity_id)
        if prior is None:
            abort(404)
        templates = files.program_template_paths() | web_programs.user_programs(root)
        filename = request.args.get("program")
        if filename and filename not in templates:
            raise ValueError("Выбери программу из папки programs/.")
        repository = _garmin_repository(root)
        try:
            workout = repository.read_activity(activity_id)
        except GARMIN_ERRORS:
            return render_template("error.html", message="Не удалось прочитать подходы из Garmin."), 502
        title, day, before = workout
        title = prior.get("program") or title
        program = web_editor.preview_program(root, templates[filename], before) if filename else None
        edit_url = url_for("edit_activity", activity_id=activity_id, program=filename)
        version = web_editor.editor_version(before, prior, program)
        if request.method == "POST" and not compare_digest(request.form.get("version", "").encode(), version.encode()):
            message = ("Тренировка или программа изменилась после открытия. Открой её заново." if program else
                       "Тренировка изменилась после открытия. Открой её заново.")
            return render_template("error.html", message=message, back_url=edit_url), 409
        catalog = files.exercise_catalog()
        rows = before["sets"]["exerciseSets"]
        fields = web_editor.working_fields(rows, catalog, program)
        calendar_url = url_for("index", week=plan.week_start(day))

        def render_editor(message=None):
            return render_template("edit_workout.html", title=title, day=day, fields=fields, version=version,
                                   form=request.form, calendar_url=calendar_url, message=message, edit_url=edit_url,
                                   templates=templates, program=program,
                                   **web_editor.review_context(root, prior, rows, fields, program, templates)
                                   ), 400 if message else 200

        if request.method == "GET":
            return render_editor()
        try:
            edited = web_editor.edited_sets(root, rows, fields, request.form, program=program)
            if program:
                assignments = web_editor.submitted_assignments(program, request.form)
                after, names = apply_program(before, edited, assignments, program.exercises)
        except ValueError as exc:
            return render_editor(str(exc))

        reports = []

        def report(message, *, error=False):
            reports.append((message, "error" if error else "success"))

        try:
            if program:
                save_update(repository, root, activity_id, before, after, day=day, program=program.name,
                            names=names, prior=prior, report=report)
            else:
                after = {"sets": before["sets"] | {"exerciseSets": edited}}
                if not save_recorded_edits(repository, root, activity_id, workout, edited, prior, report=report):
                    report("Изменений нет.")
        except (ValueError, OSError, SQLiteError, *GARMIN_ERRORS) as exc:
            message = "Не удалось сохранить правки в Garmin." if isinstance(exc, GARMIN_ERRORS) else str(exc)
            return render_template("error.html", message=message, details=reports, back_url=edit_url), 502
        session["saved_activity"] = activity_id
        try:
            web_editor.remember_corrections(root, before, after)
        except (OSError, ValueError, SQLiteError):
            flash("Не удалось запомнить замену для следующих тренировок.", "error")
        for message, category in reports:
            flash(message, category)
        return redirect(calendar_url, 303)

    @app.route("/restore", methods=["GET", "POST"])
    def undo_edit():
        folder = root / "backups"
        paths = {path.name: path for path in folder.glob("*-*.json") if not path.is_symlink() and path.is_file()}
        if request.method == "POST":
            path = paths.get(request.form.get("backup"))
            ident = request.form.get("confirm", type=int)
            if not path or not ident or not path.name.startswith(f"{ident}-"):
                raise ValueError("Подтверди выбор резервной копии.")
            try:
                restore(_garmin_repository(root), root, path, confirmed_activity_id=ident)
            except GARMIN_ERRORS:
                raise ValueError("Не удалось подтвердить восстановление. Проверь тренировку в Garmin.") from None
            flash("Garmin подтвердил восстановление тренировки.", "success")
            return redirect(url_for("undo_edit"), 303)
        backups = []
        names = {str(ident): title for ident, _, title in files.workout_summaries(root, date.min, date.max)}
        for name, path in paths.items():
            ident = name.partition("-")[0]
            if not ident.isdecimal() or len(ident) > 19 or int(ident) >= 2**63:
                continue
            changed = datetime.fromtimestamp(path.stat().st_mtime)
            backups.append((name, changed, ident, names.get(ident, "Тренировка")))
        backups.sort(key=lambda item: item[1], reverse=True)
        return render_template("restore.html", backups=backups)

    @app.post("/sync")
    def sync_garmin():
        today = date.today()
        auto = request.form.get("auto") == "1"
        if "week" in request.form:
            monday = plan.week_start(_day(request.form["week"]))
            end = min(today, monday + timedelta(days=6))
            target = url_for("index", week=monday)
        else:
            end = today
            target = url_for("settings" if "start" in request.form else "home")
        start = end - timedelta(days=13)
        if "start" in request.form or "end" in request.form:
            start, end = _day(request.form.get("start", "")), _day(request.form.get("end", ""))
            if not start <= end <= today:
                raise ValueError("Выбери период от первой даты до последней, не позже сегодняшнего дня.")
        if not sync_lock.acquire(blocking=False):
            if auto:
                return "", 204
            flash("Синхронизация уже идёт.", "error")
            return redirect(target, 303)
        try:
            status = web_settings.sync_status(root)
            now = datetime.now()
            if auto and (not g.settings.get("auto", True) or not (root / TOKEN_FILE).is_file()
                         or now.timestamp() - status.get("attempt", 0) < 900):
                return "", 204
            if end == today:
                status["attempt"] = now.timestamp()
            try:
                repository = _garmin_repository(root)
            except ValueError as exc:
                status["error"] = str(exc)
            else:
                report = sync(root, repository, start, end)
                if report.failures or report.search_error:
                    status["error"] = (f"Синхронизация неполная: в журнале обновлено {report.with_sets + report.no_sets}, "
                                       f"ошибок загрузки — {len(report.failures) + bool(report.search_error)}. Повтори позже.")
                else:
                    status.pop("error", None)
                    status["success"] = datetime.now().strftime("%d.%m.%Y в %H:%M")
                    status["period"] = f"{start:%d.%m.%Y} — {end:%d.%m.%Y}"
                    if not auto:
                        flash(f"Тренировок сверено с Garmin: {report.total}.", "success")
            files.write_json(root / "sync-status.json", status)
            if auto:
                return {"refresh": True}
            if "error" in status:
                flash(status["error"], "error")
            return redirect(target, 303)
        finally:
            sync_lock.release()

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


def serve(root, port, *, open_browser=False):
    app = create_app(root)
    with make_server("127.0.0.1", port, app, threaded=True) as server:
        server.daemon_threads = False  # Finish in-flight Garmin writes on shutdown.
        url = f"http://127.0.0.1:{port}/"
        click.echo(tr("Open {url} in your browser. Press Ctrl+C to stop.", url=url))
        if open_browser:
            import webbrowser

            @app.post("/stop")
            def stop():
                server.shutdown()
                return "Сервер остановлен. Можно закрыть вкладку."

            app.jinja_env.globals["can_stop"] = True
            webbrowser.open(url)
        server.serve_forever()
