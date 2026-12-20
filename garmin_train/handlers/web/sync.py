from datetime import date, timedelta

from fastapi import Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from garmin_train.errors import InputError
from garmin_train.handlers.web.common import flash, parse_day, render_error, url_for
from garmin_train.handlers.web.constants.sync import DEFAULT_LOOKBACK
from garmin_train.handlers.web.dependencies import (
    Fields,
    PreferencesDep,
    StateDep,
    WorkspaceDep,
)
from garmin_train.models.calendar import week_start
from garmin_train.services.sync import sync_with_status


def _period(request: Request, form: Fields, today: date) -> tuple[date, date, str]:
    if "week" in form:
        monday = week_start(parse_day(form["week"]))
        end = min(today, monday + timedelta(days=6))
        target = url_for(request, "index", week=monday)
    else:
        end = today
        target = url_for(request, "settings" if "start" in form else "home")
    if "start" in form or "end" in form:
        start, end = parse_day(form.get("start", "")), parse_day(form.get("end", ""))
        if not start <= end <= today:
            raise InputError("Выбери период от первой даты до последней, не позже сегодняшнего дня.")
    else:
        start = end - DEFAULT_LOOKBACK
    return start, end, target


def sync_garmin(
    request: Request,
    form: Fields,
    workspace: WorkspaceDep,
    state: StateDep,
    preferences: PreferencesDep,
) -> Response:
    today = date.today()
    auto = form.get("auto") == "1"
    start, end, target = _period(request, form, today)
    if not state.sync_lock.acquire(blocking=False):
        if auto:
            return Response(status_code=204)
        flash(request, "Синхронизация уже идёт.", "error")
        return RedirectResponse(target, 303)
    try:
        result = sync_with_status(
            workspace, start, end, today, auto=auto, enabled=preferences.get("auto", True)
        )
        if result is None:
            return Response(status_code=204)
        if auto:
            return JSONResponse({"refresh": True})
        if result.error is not None:
            return render_error(request, result.error)
        flash(request, f"Тренировок сверено с Garmin: {result.total}.", "success")
        return RedirectResponse(target, 303)
    finally:
        state.sync_lock.release()
