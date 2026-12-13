import time
from datetime import date
from pathlib import Path
from secrets import token_urlsafe
from threading import Lock

from flask import (
    Flask,
    Response,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from flask.typing import ResponseReturnValue

from garmin_train.application import plan
from garmin_train.domain.constants.plan import WEEKDAYS
from garmin_train.repositories import chatgpt, files, preferences
from garmin_train.repositories.calendar import Calendar
from garmin_train.repositories.constants.garmin import GARMIN_ERRORS, TOKEN_FILE
from garmin_train.repositories.garmin import GarminRepository
from garmin_train.repositories.programs import user_programs
from garmin_train.web.constants.sync import DEFAULT_LOOKBACK


def _schedule(root: Path, calendar: Calendar) -> tuple[list[int], dict[str, str], dict[str, str]]:
    days, selected = plan.calendar_defaults(calendar)
    choices = selected.copy()
    for reference in [*files.list_programs(), *user_programs(root).values()]:
        ref = str(reference)
        if ref not in choices:
            try:
                choices[ref] = calendar.load_program(ref)[0]
            except ValueError:
                continue  # Numbered review templates cannot be scheduled.
    return days, selected, choices


def register(app: Flask, root: Path, calendar: Calendar) -> None:
    pending: tuple[str, float, dict[str, object]] | None = None
    login_lock = Lock()

    @app.get("/settings")
    def settings() -> str:
        days, selected, choices = _schedule(root, calendar)
        today = date.today()
        return render_template(
            "settings.html",
            days=days,
            weekdays=WEEKDAYS,
            selected=selected,
            choices=choices,
            today=today,
            start=today - DEFAULT_LOOKBACK,
            status=preferences.sync_status(root),
            connected=(root / TOKEN_FILE).is_file(),
            chat_connected=chatgpt.connected(root),
            mfa=pending and pending[0] == session.get("challenge") and pending[1] > time.monotonic(),
        )

    @app.post("/settings")
    def save_settings() -> ResponseReturnValue:
        theme = request.form.get("theme", "")
        if theme not in ("auto", "light", "dark"):
            raise ValueError("Выбери оформление из списка.")
        preferences.save_preferences(
            root, {"auto": "auto" in request.form, "pounds": "pounds" in request.form, "theme": theme}
        )
        flash("Настройки сохранены.", "success")
        return redirect(url_for("settings"), 303)

    @app.post("/settings/schedule")
    def save_schedule() -> ResponseReturnValue:
        _, _, choices = _schedule(root, calendar)
        days = list(dict.fromkeys(request.form.getlist("weekday")))
        programs = list(dict.fromkeys(request.form.getlist("program")))
        if not days or not programs or set(days).difference(WEEKDAYS) or set(programs).difference(choices):
            raise ValueError("Выбери дни недели и хотя бы одну программу из списка.")
        calendar.save_schedule(days, programs)
        flash("Новое расписание действует для неподтверждённых недель.", "success")
        return redirect(url_for("settings"), 303)

    @app.post("/settings/garmin")
    def login_garmin() -> ResponseReturnValue:
        nonlocal pending
        if not login_lock.acquire(blocking=False):
            raise ValueError("Вход уже выполняется.")
        try:
            if "code" in request.form:
                if (
                    not pending
                    or pending[0] != session.pop("challenge", None)
                    or pending[1] <= time.monotonic()
                ):
                    raise ValueError("Время для ввода кода истекло. Войди заново.")
                state, pending = pending[2], None
                GarminRepository.finish_login(root, state, request.form["code"].strip())
            else:
                email, password = request.form.get("email", "").strip(), request.form.get("password", "")
                if not email or not password:
                    raise ValueError("Введи почту и пароль Garmin.")
                mfa_state = GarminRepository.begin_login(root, email, password)
                pending = None
                if mfa_state is not None:
                    challenge = session["challenge"] = token_urlsafe(24)
                    pending = challenge, time.monotonic() + 300, mfa_state
                    return redirect(url_for("settings", _anchor="garmin"), 303)
            preferences.clear_sync_status(root)
            flash("Вход в Garmin выполнен.", "success")
            return redirect(url_for("home"), 303)
        except GARMIN_ERRORS:
            raise ValueError("Не удалось войти в Garmin. Проверь данные входа и соединение.") from None
        finally:
            login_lock.release()

    @app.post("/settings/chatgpt")
    def login_chatgpt() -> ResponseReturnValue:
        chatgpt.login(root)
        flash("Вход в ChatGPT выполнен.", "success")
        return redirect(url_for("settings"), 303)

    @app.post("/settings/backup")
    def database_backup() -> Response:
        with files.database_backup(root) as path:
            return send_file(
                path.open("rb"),
                as_attachment=True,
                download_name=f"training-{date.today()}.sqlite3",
                mimetype="application/vnd.sqlite3",
            )
