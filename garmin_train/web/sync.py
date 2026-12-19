from datetime import date, datetime, timedelta
from threading import Lock

from flask import Flask, flash, g, redirect, request, url_for
from flask.typing import ResponseReturnValue

from garmin_train.application.plan import week_start
from garmin_train.application.sync import sync
from garmin_train.application.workspace import Workspace
from garmin_train.web.common import parse_day
from garmin_train.web.constants.sync import AUTO_SYNC_INTERVAL_SECONDS, DEFAULT_LOOKBACK


def register(app: Flask, workspace: Workspace) -> None:
    preferences = workspace.settings
    sync_lock = Lock()

    @app.post("/sync")
    def sync_garmin() -> ResponseReturnValue:
        today = date.today()
        auto = request.form.get("auto") == "1"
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
        if not sync_lock.acquire(blocking=False):
            if auto:
                return "", 204
            flash("Синхронизация уже идёт.", "error")
            return redirect(target, 303)
        try:
            status = preferences.sync_status()
            now = datetime.now()
            if auto and (
                not g.settings.get("auto", True)
                or not workspace.garmin.connected()
                or now.timestamp() - status.get("attempt", 0) < AUTO_SYNC_INTERVAL_SECONDS
            ):
                return "", 204
            if end == today:
                status["attempt"] = now.timestamp()
            try:
                repository = workspace.garmin.connect()
            except ValueError as exc:
                status["error"] = str(exc)
            else:
                report = sync(workspace.journal, repository, start, end)
                if report.failures or report.search_error:
                    status["error"] = (
                        f"Синхронизация неполная: в журнале обновлено {report.with_sets + report.no_sets}, "
                        f"ошибок загрузки — {len(report.failures) + bool(report.search_error)}. Повтори позже."
                    )
                else:
                    status.pop("error", None)
                    status["success"] = datetime.now().strftime("%d.%m.%Y в %H:%M")
                    status["period"] = f"{start:%d.%m.%Y} — {end:%d.%m.%Y}"
                    if not auto:
                        flash(f"Тренировок сверено с Garmin: {report.total}.", "success")
            preferences.save_sync_status(status)
            if auto:
                return {"refresh": True}
            if "error" in status:
                flash(status["error"], "error")
            return redirect(target, 303)
        finally:
            sync_lock.release()
