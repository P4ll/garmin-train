from datetime import date
from hashlib import sha256
from json import dumps

from fastapi import Request, Response
from fastapi.responses import RedirectResponse

from garmin_train.actions.training import gym_workout, send_to_watch
from garmin_train.handlers.web.common import (
    STATIC,
    flash,
    parse_day,
    render,
    url_for,
)
from garmin_train.handlers.web.dependencies import Fields, WorkspaceDep


def gym(request: Request, form: Fields, workspace: WorkspaceDep) -> Response:
    today = date.today()
    day = parse_day(request.query_params.get("day", str(today)))
    title, blocks, confirmed = gym_workout(workspace.calendar, workspace.journal, day, today)
    payload = workspace.garmin.watch_program(title, blocks)
    version = sha256(dumps([str(day), payload], sort_keys=True).encode()).hexdigest()
    if request.method == "POST":
        if form.get("version") != version or form.get("confirm") != "yes":
            raise ValueError("Проверь актуальный план и подтверди отправку.")
        if request.session.get("pushed") == version:
            raise ValueError("Эта тренировка уже отправлена с этого браузера.")

        def mark_uploaded() -> None:
            request.session["pushed"] = version

        send_to_watch(workspace.garmin, payload, mark_uploaded)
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
    return render(request, "gym.html", **context)
