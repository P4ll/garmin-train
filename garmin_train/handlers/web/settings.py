import time
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from secrets import token_urlsafe
from typing import Annotated

from fastapi import Depends, Request, Response
from fastapi.responses import FileResponse, RedirectResponse

from garmin_train.actions import plan
from garmin_train.actions.programs import schedule_choices
from garmin_train.actions.workspace import Workspace
from garmin_train.handlers.web.common import flash, render, url_for
from garmin_train.handlers.web.constants.sync import DEFAULT_LOOKBACK
from garmin_train.handlers.web.dependencies import (
    Fields,
    StateDep,
    WebState,
    WorkspaceDep,
)


def settings(request: Request, workspace: WorkspaceDep, state: StateDep) -> Response:
    days, selected, choices = schedule_choices(workspace)
    today = date.today()
    return render(
        request, "settings.html",
        days=days,
        weekdays=plan.WEEKDAYS,
        selected=selected,
        choices=choices,
        today=today,
        start=today - DEFAULT_LOOKBACK,
        status=workspace.settings.sync_status(),
        connected=workspace.garmin.connected(),
        chat_connected=workspace.assistant.connected(),
        mfa=state.pending and state.pending[0] == request.session.get("challenge") and state.pending[1] > time.monotonic(),
    )


def save_settings(request: Request, form: Fields, workspace: WorkspaceDep) -> Response:
    theme = form.get("theme", "")
    if theme not in ("auto", "light", "dark"):
        raise ValueError("Выбери оформление из списка.")
    workspace.settings.save_preferences(
        {"auto": "auto" in form, "pounds": "pounds" in form, "theme": theme}
    )
    flash(request, "Настройки сохранены.", "success")
    return RedirectResponse(url_for(request, "settings"), 303)


def save_schedule(request: Request, form: Fields, workspace: WorkspaceDep) -> Response:
    _, _, choices = schedule_choices(workspace)
    days = list(dict.fromkeys(form.getlist("weekday")))
    programs = list(dict.fromkeys(form.getlist("program")))
    plan.save_schedule(workspace.calendar, days, programs, choices)
    flash(request, "Новое расписание действует для неподтверждённых недель.", "success")
    return RedirectResponse(url_for(request, "settings"), 303)


def login_garmin(request: Request, form: Fields, workspace: WorkspaceDep, state: StateDep) -> Response:
    if not state.login_lock.acquire(blocking=False):
        raise ValueError("Вход уже выполняется.")
    try:
        if "code" in form:
            _finish_login(request, workspace, state, form["code"])
        else:
            email, password = form.get("email", "").strip(), form.get("password", "")
            if not email or not password:
                raise ValueError("Введи почту и пароль Garmin.")
            mfa_state = workspace.garmin.begin_login(email, password)
            state.pending = None
            if mfa_state is not None:
                challenge = request.session["challenge"] = token_urlsafe(24)
                state.pending = challenge, time.monotonic() + 300, mfa_state
                return RedirectResponse(url_for(request, "settings", _anchor="garmin"), 303)
        workspace.settings.clear_sync_status()
        flash(request, "Вход в Garmin выполнен.", "success")
        return RedirectResponse(url_for(request, "home"), 303)
    except workspace.garmin.errors:
        raise ValueError("Не удалось войти в Garmin. Проверь данные входа и соединение.") from None
    finally:
        state.login_lock.release()


def login_chatgpt(request: Request, workspace: WorkspaceDep) -> Response:
    workspace.assistant.login()
    flash(request, "Вход в ChatGPT выполнен.", "success")
    return RedirectResponse(url_for(request, "settings"), 303)


def _finish_login(request: Request, workspace: Workspace, state: WebState, code: str) -> None:
    if (
        not state.pending
        or state.pending[0] != request.session.pop("challenge", None)
        or state.pending[1] <= time.monotonic()
    ):
        raise ValueError("Время для ввода кода истекло. Войди заново.")
    challenge, state.pending = state.pending[2], None
    workspace.garmin.finish_login(challenge, code.strip())


def _backup_path(workspace: WorkspaceDep) -> Iterator[Path]:
    with workspace.settings.database_backup() as path:
        yield path


def database_backup(path: Annotated[Path, Depends(_backup_path)]) -> FileResponse:
    return FileResponse(path, filename=f"training-{date.today()}.sqlite3", media_type="application/vnd.sqlite3")
