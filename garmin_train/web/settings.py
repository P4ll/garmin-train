import time
from datetime import date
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
from garmin_train.application.programs import schedule_choices
from garmin_train.application.workspace import Workspace
from garmin_train.web.constants.sync import DEFAULT_LOOKBACK


def register(app: Flask, workspace: Workspace) -> None:
    preferences, garmin = workspace.settings, workspace.garmin
    pending: tuple[str, float, dict[str, object]] | None = None
    login_lock = Lock()

    @app.get("/settings")
    def settings() -> str:
        days, selected, choices = schedule_choices(workspace)
        today = date.today()
        return render_template(
            "settings.html",
            days=days,
            weekdays=plan.WEEKDAYS,
            selected=selected,
            choices=choices,
            today=today,
            start=today - DEFAULT_LOOKBACK,
            status=preferences.sync_status(),
            connected=garmin.connected(),
            chat_connected=workspace.assistant.connected(),
            mfa=pending and pending[0] == session.get("challenge") and pending[1] > time.monotonic(),
        )

    @app.post("/settings")
    def save_settings() -> ResponseReturnValue:
        theme = request.form.get("theme", "")
        if theme not in ("auto", "light", "dark"):
            raise ValueError("Выбери оформление из списка.")
        preferences.save_preferences(
            {"auto": "auto" in request.form, "pounds": "pounds" in request.form, "theme": theme}
        )
        flash("Настройки сохранены.", "success")
        return redirect(url_for("settings"), 303)

    @app.post("/settings/schedule")
    def save_schedule() -> ResponseReturnValue:
        _, _, choices = schedule_choices(workspace)
        days = list(dict.fromkeys(request.form.getlist("weekday")))
        programs = list(dict.fromkeys(request.form.getlist("program")))
        plan.save_schedule(workspace.calendar, days, programs, choices)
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
                garmin.finish_login(state, request.form["code"].strip())
            else:
                email, password = request.form.get("email", "").strip(), request.form.get("password", "")
                if not email or not password:
                    raise ValueError("Введи почту и пароль Garmin.")
                mfa_state = garmin.begin_login(email, password)
                pending = None
                if mfa_state is not None:
                    challenge = session["challenge"] = token_urlsafe(24)
                    pending = challenge, time.monotonic() + 300, mfa_state
                    return redirect(url_for("settings", _anchor="garmin"), 303)
            preferences.clear_sync_status()
            flash("Вход в Garmin выполнен.", "success")
            return redirect(url_for("home"), 303)
        except garmin.errors:
            raise ValueError("Не удалось войти в Garmin. Проверь данные входа и соединение.") from None
        finally:
            login_lock.release()

    @app.post("/settings/chatgpt")
    def login_chatgpt() -> ResponseReturnValue:
        workspace.assistant.login()
        flash("Вход в ChatGPT выполнен.", "success")
        return redirect(url_for("settings"), 303)

    @app.post("/settings/backup")
    def database_backup() -> Response:
        with preferences.database_backup() as path:
            return send_file(
                path.open("rb"),
                as_attachment=True,
                download_name=f"training-{date.today()}.sqlite3",
                mimetype="application/vnd.sqlite3",
            )
