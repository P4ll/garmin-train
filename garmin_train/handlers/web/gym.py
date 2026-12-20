from datetime import date
from hashlib import sha256
from json import dumps
from typing import Literal

from fastapi import Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ValidationError

from garmin_train.errors import InputError
from garmin_train.handlers.web.common import (
    STATIC,
    flash,
    parse_day,
    render,
    url_for,
)
from garmin_train.handlers.web.dependencies import (
    CalendarDep,
    Fields,
    GarminDep,
    JournalDep,
    LibraryDep,
)
from garmin_train.services.training.training import gym_workout, send_to_watch


class _SendForm(BaseModel):
    version: str
    confirm: Literal["yes"]
    retry: str | None = None


def gym(
    request: Request, form: Fields, calendar: CalendarDep, journal: JournalDep, library: LibraryDep, garmin: GarminDep
) -> Response:
    today = date.today()
    day = parse_day(request.query_params.get("day", str(today)))
    title, blocks, confirmed = gym_workout(calendar, library, journal, day, today)
    payload = garmin.watch_program(title, blocks)
    version = sha256(dumps([str(day), payload], sort_keys=True).encode()).hexdigest()
    if request.method == "POST":
        message = "Проверь актуальный план и подтверди отправку."
        try:
            values = _SendForm.model_validate(
                {"version": form.get("version"), "confirm": form.get("confirm"), "retry": form.get("retry")},
                strict=True,
            )
        except ValidationError:
            raise InputError(message) from None
        if values.version != version:
            raise InputError(message)
        send_to_watch(garmin, payload, version, values.retry)
        flash(request, "Garmin принял запрос отправки. Синхронизируй часы с Garmin Connect.", "success")
        return RedirectResponse(url_for(request, "gym", day=day), 303)
    context = {"title": title, "blocks": blocks, "day": day, "confirmed": confirmed, "version": version}
    if request.query_params.get("offline") == "1":
        response = render(
            request, "gym_offline.html",
            **context,
            offline=True,
            css="\n".join((STATIC / name).read_text(encoding="utf-8") for name in ("training.css", "gym.css")),
            script=(STATIC / "gym.js").read_text(encoding="utf-8"),
        )
        response.headers["Content-Disposition"] = f'attachment; filename="gym-{day}.html"'
        return response
    return render(request, "gym.html", **context, receipt=garmin.uploads.receipt(version))
