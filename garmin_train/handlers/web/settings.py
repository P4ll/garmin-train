import time
from datetime import date
from secrets import token_urlsafe
from threading import Lock

from flask import (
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

from garmin_train.actions import plan
from garmin_train.actions.programs import schedule_choices
from garmin_train.actions.workspace import Workspace
from garmin_train.handlers.web.constants.sync import DEFAULT_LOOKBACK


class SettingsViews:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self.preferences = workspace.settings
        self.garmin = workspace.garmin
        self.pending: tuple[str, float, dict[str, object]] | None = None
        self.login_lock = Lock()

    def settings(self) -> str:
        days, selected, choices = schedule_choices(self.workspace)
        today = date.today()
        return render_template(
            "settings.html",
            days=days,
            weekdays=plan.WEEKDAYS,
            selected=selected,
            choices=choices,
            today=today,
            start=today - DEFAULT_LOOKBACK,
            status=self.preferences.sync_status(),
            connected=self.garmin.connected(),
            chat_connected=self.workspace.assistant.connected(),
            mfa=self.pending and self.pending[0] == session.get("challenge") and self.pending[1] > time.monotonic(),
        )

    def save_settings(self) -> ResponseReturnValue:
        theme = request.form.get("theme", "")
        if theme not in ("auto", "light", "dark"):
            raise ValueError("Выбери оформление из списка.")
        self.preferences.save_preferences(
            {"auto": "auto" in request.form, "pounds": "pounds" in request.form, "theme": theme}
        )
        flash("Настройки сохранены.", "success")
        return redirect(url_for("settings"), 303)

    def save_schedule(self) -> ResponseReturnValue:
        _, _, choices = schedule_choices(self.workspace)
        days = list(dict.fromkeys(request.form.getlist("weekday")))
        programs = list(dict.fromkeys(request.form.getlist("program")))
        plan.save_schedule(self.workspace.calendar, days, programs, choices)
        flash("Новое расписание действует для неподтверждённых недель.", "success")
        return redirect(url_for("settings"), 303)

    def login_garmin(self) -> ResponseReturnValue:
        if not self.login_lock.acquire(blocking=False):
            raise ValueError("Вход уже выполняется.")
        try:
            if "code" in request.form:
                self._finish_login()
            else:
                email, password = request.form.get("email", "").strip(), request.form.get("password", "")
                if not email or not password:
                    raise ValueError("Введи почту и пароль Garmin.")
                mfa_state = self.garmin.begin_login(email, password)
                self.pending = None
                if mfa_state is not None:
                    challenge = session["challenge"] = token_urlsafe(24)
                    self.pending = challenge, time.monotonic() + 300, mfa_state
                    return redirect(url_for("settings", _anchor="garmin"), 303)
            self.preferences.clear_sync_status()
            flash("Вход в Garmin выполнен.", "success")
            return redirect(url_for("home"), 303)
        except self.garmin.errors:
            raise ValueError("Не удалось войти в Garmin. Проверь данные входа и соединение.") from None
        finally:
            self.login_lock.release()

    def login_chatgpt(self) -> ResponseReturnValue:
        self.workspace.assistant.login()
        flash("Вход в ChatGPT выполнен.", "success")
        return redirect(url_for("settings"), 303)

    def database_backup(self) -> Response:
        with self.preferences.database_backup() as path:
            return send_file(
                path.open("rb"),
                as_attachment=True,
                download_name=f"training-{date.today()}.sqlite3",
                mimetype="application/vnd.sqlite3",
            )

    def _finish_login(self) -> None:
        if (
            not self.pending
            or self.pending[0] != session.pop("challenge", None)
            or self.pending[1] <= time.monotonic()
        ):
            raise ValueError("Время для ввода кода истекло. Войди заново.")
        state, self.pending = self.pending[2], None
        self.garmin.finish_login(state, request.form["code"].strip())
