from datetime import date, timedelta
from threading import Lock

from flask import flash, g, redirect, request, url_for
from flask.typing import ResponseReturnValue

from garmin_train.actions.plan import week_start
from garmin_train.actions.sync import sync_with_status
from garmin_train.actions.workspace import Workspace
from garmin_train.handlers.web.common import parse_day
from garmin_train.handlers.web.constants.sync import DEFAULT_LOOKBACK


def _period(today: date) -> tuple[date, date, str]:
    if "week" in request.form:
        monday = week_start(parse_day(request.form["week"]))
        end = min(today, monday + timedelta(days=6))
        target = url_for("index", week=monday)
    else:
        end = today
        target = url_for("settings" if "start" in request.form else "home")
    if "start" in request.form or "end" in request.form:
        start, end = parse_day(request.form.get("start", "")), parse_day(request.form.get("end", ""))
        if not start <= end <= today:
            raise ValueError("Выбери период от первой даты до последней, не позже сегодняшнего дня.")
    else:
        start = end - DEFAULT_LOOKBACK
    return start, end, target


class SyncViews:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self.sync_lock = Lock()

    def sync_garmin(self) -> ResponseReturnValue:
        today = date.today()
        auto = request.form.get("auto") == "1"
        start, end, target = _period(today)
        if not self.sync_lock.acquire(blocking=False):
            if auto:
                return "", 204
            flash("Синхронизация уже идёт.", "error")
            return redirect(target, 303)
        try:
            result = sync_with_status(
                self.workspace, start, end, today, auto=auto, enabled=g.settings.get("auto", True)
            )
            if result is None:
                return "", 204
            if auto:
                return {"refresh": True}
            if result.error is not None:
                flash(result.error, "error")
            else:
                flash(f"Тренировок сверено с Garmin: {result.total}.", "success")
            return redirect(target, 303)
        finally:
            self.sync_lock.release()
