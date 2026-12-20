import time
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from secrets import token_urlsafe
from typing import Annotated, Literal

from fastapi import Depends, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    TypeAdapter,
    ValidationError,
)

from garmin_train.errors import AuthenticationError, ConflictError, InputError
from garmin_train.handlers.web.common import flash, render, url_for
from garmin_train.handlers.web.constants.sync import DEFAULT_LOOKBACK
from garmin_train.handlers.web.dependencies import (
    AssistantDep,
    CalendarDep,
    Fields,
    GarminDep,
    LibraryDep,
    SettingsDep,
    StateDep,
    WebState,
    WorkspaceDep,
)
from garmin_train.services.constants.calendar import WEEKDAYS
from garmin_train.services.planning import calendar as planning
from garmin_train.services.planning.calendar import schedule_choices
from garmin_train.services.workspace import GarminAccess


class _PreferencesForm(BaseModel):
    auto: bool
    pounds: bool
    theme: Literal["auto", "light", "dark"]


class _ScheduleForm(BaseModel):
    weekday: Annotated[list[str], Field(min_length=1)]
    program: Annotated[list[str], Field(min_length=1)]


class _GarminCredentials(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    email: Annotated[str, Field(min_length=1)]
    password: Annotated[SecretStr, Field(min_length=1)]


_MFA_CODE: TypeAdapter[str] = TypeAdapter(
    Annotated[str, Field(min_length=1)], config=ConfigDict(hide_input_in_errors=True)
)


def settings(request: Request, workspace: WorkspaceDep, state: StateDep) -> Response:
    days, selected, choices = schedule_choices(workspace.calendar, workspace.library)
    today = date.today()
    return render(
        request, "settings.html",
        days=days,
        weekdays=WEEKDAYS,
        selected=selected,
        choices=choices,
        today=today,
        start=today - DEFAULT_LOOKBACK,
        status=workspace.settings.sync_status(),
        connected=workspace.garmin.connected(),
        chat_connected=workspace.assistant.connected(),
        mfa=state.pending and state.pending[0] == request.session.get("challenge") and state.pending[1] > time.monotonic(),
    )


def save_settings(request: Request, form: Fields, settings: SettingsDep) -> Response:
    try:
        values = _PreferencesForm.model_validate(
            {"auto": "auto" in form, "pounds": "pounds" in form, "theme": form.get("theme", "")}, strict=True
        )
    except ValidationError:
        raise InputError("Выбери оформление из списка.") from None
    settings.save_preferences({"auto": values.auto, "pounds": values.pounds, "theme": values.theme})
    flash(request, "Настройки сохранены.", "success")
    return RedirectResponse(url_for(request, "settings"), 303)


def save_schedule(request: Request, form: Fields, calendar: CalendarDep, library: LibraryDep) -> Response:
    _, _, choices = schedule_choices(calendar, library)
    try:
        values = _ScheduleForm.model_validate(
            {"weekday": form.getlist("weekday"), "program": form.getlist("program")}, strict=True
        )
    except ValidationError:
        raise InputError("Выбери дни недели и хотя бы одну программу из списка.") from None
    planning.save_schedule(calendar, list(dict.fromkeys(values.weekday)), list(dict.fromkeys(values.program)), choices)
    flash(request, "Новое расписание действует для неподтверждённых недель.", "success")
    return RedirectResponse(url_for(request, "settings"), 303)


def login_garmin(
    request: Request, form: Fields, garmin: GarminDep, settings: SettingsDep, state: StateDep
) -> Response:
    if not state.login_lock.acquire(blocking=False):
        raise ConflictError("Вход уже выполняется.")
    try:
        if "code" in form:
            _finish_login(request, garmin, state, form["code"])
        else:
            try:
                values = _GarminCredentials.model_validate(
                    {"email": form.get("email", "").strip(), "password": form.get("password", "")}, strict=True
                )
            except ValidationError:
                raise InputError("Введи почту и пароль Garmin.") from None
            mfa_state = garmin.begin_login(values.email, values.password.get_secret_value())
            state.pending = None
            if mfa_state is not None:
                challenge = request.session["challenge"] = token_urlsafe(24)
                state.pending = challenge, time.monotonic() + 300, mfa_state
                return RedirectResponse(url_for(request, "settings", _anchor="garmin"), 303)
        settings.clear_sync_status()
        flash(request, "Вход в Garmin выполнен.", "success")
        return RedirectResponse(url_for(request, "home"), 303)
    finally:
        state.login_lock.release()


def login_chatgpt(request: Request, assistant: AssistantDep) -> Response:
    assistant.login()
    flash(request, "Вход в ChatGPT выполнен.", "success")
    return RedirectResponse(url_for(request, "settings"), 303)


def _finish_login(request: Request, garmin: GarminAccess, state: WebState, code: str) -> None:
    if (
        not state.pending
        or state.pending[0] != request.session.pop("challenge", None)
        or state.pending[1] <= time.monotonic()
    ):
        raise InputError("Время для ввода кода истекло. Войди заново.")
    challenge, state.pending = state.pending[2], None
    try:
        validated = _MFA_CODE.validate_python(code.strip(), strict=True)
    except ValidationError:
        raise AuthenticationError(
            "Garmin rejected the sign-in. Check your email, password or code and try again."
        ) from None
    garmin.finish_login(challenge, validated)


def _backup_path(settings: SettingsDep) -> Iterator[Path]:
    with settings.database_backup() as path:
        yield path


def database_backup(path: Annotated[Path, Depends(_backup_path)]) -> FileResponse:
    return FileResponse(path, filename=f"training-{date.today()}.sqlite3", media_type="application/vnd.sqlite3")
