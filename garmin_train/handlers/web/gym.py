from datetime import date
from hashlib import sha256
from json import dumps
from pathlib import Path
from typing import cast

from flask import (
    Response,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask.typing import ResponseReturnValue

from garmin_train.actions.training import gym_workout, send_to_watch
from garmin_train.actions.workspace import Workspace
from garmin_train.handlers.web.common import parse_day


class GymViews:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    def gym(self) -> ResponseReturnValue:
        today = date.today()
        day = parse_day(request.args.get("day", str(today)))
        title, blocks, confirmed = gym_workout(self.workspace.calendar, self.workspace.journal, day, today)
        payload = self.workspace.garmin.watch_program(title, blocks)
        version = sha256(dumps([str(day), payload], sort_keys=True).encode()).hexdigest()
        if request.method == "POST":
            if request.form.get("version") != version or request.form.get("confirm") != "yes":
                raise ValueError("Проверь актуальный план и подтверди отправку.")
            if session.get("pushed") == version:
                raise ValueError("Эта тренировка уже отправлена с этого браузера.")

            def mark_uploaded() -> None:
                session["pushed"] = version

            send_to_watch(self.workspace.garmin, payload, mark_uploaded)
            flash("Garmin принял запрос отправки. Синхронизируй часы с Garmin Connect.", "success")
            return redirect(url_for("gym", day=day), 303)
        context = {"title": title, "blocks": blocks, "day": day, "confirmed": confirmed, "version": version}
        if request.args.get("offline") == "1":
            static = Path(cast(str, current_app.static_folder))
            html = render_template(
                "gym_offline.html",
                **context,
                offline=True,
                css="\n".join((static / name).read_text(encoding="utf-8") for name in ("training.css", "gym.css")),
                script=(static / "gym.js").read_text(encoding="utf-8"),
            )
            return Response(html, headers={"Content-Disposition": f'attachment; filename="gym-{day}.html"'})
        return render_template("gym.html", **context)
