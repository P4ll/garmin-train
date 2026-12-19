from datetime import date
from hashlib import sha256
from json import dumps
from pathlib import Path
from typing import cast

from flask import (
    Flask,
    Response,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask.typing import ResponseReturnValue

from garmin_train.application.ports import Schedule, TrainingHistory
from garmin_train.application.training import gym_workout
from garmin_train.repositories.constants.garmin import GARMIN_ERRORS
from garmin_train.repositories.watch import watch_program
from garmin_train.web.common import connect_garmin, parse_day


def register(app: Flask, root: Path, calendar: Schedule, journal: TrainingHistory) -> None:
    @app.route("/gym", methods=["GET", "POST"])
    def gym() -> ResponseReturnValue:
        today = date.today()
        day = parse_day(request.args.get("day", str(today)))
        title, blocks, confirmed = gym_workout(calendar, journal, day, today)
        payload = watch_program(title, blocks)
        version = sha256(dumps([str(day), payload], sort_keys=True).encode()).hexdigest()
        if request.method == "POST":
            if request.form.get("version") != version or request.form.get("confirm") != "yes":
                raise ValueError("Проверь актуальный план и подтверди отправку.")
            if session.get("pushed") == version:
                raise ValueError("Эта тренировка уже отправлена с этого браузера.")
            watch = connect_garmin(root)
            try:
                workout_id = watch.upload_program(payload)
            except (*GARMIN_ERRORS, ValueError):
                raise ValueError(
                    "Загрузка не подтверждена. Перед повтором проверь библиотеку Garmin Connect."
                ) from None
            session["pushed"] = version
            try:
                watch.push_program(workout_id)
            except (*GARMIN_ERRORS, ValueError, KeyError):
                raise ValueError(
                    f"Программа {workout_id} создана, отправка на часы не подтверждена. "
                    "Отправь её из библиотеки Garmin Connect."
                ) from None
            flash("Garmin принял запрос отправки. Синхронизируй часы с Garmin Connect.", "success")
            return redirect(url_for("gym", day=day), 303)
        context = {"title": title, "blocks": blocks, "day": day, "confirmed": confirmed, "version": version}
        if request.args.get("offline") == "1":
            static = Path(cast(str, app.static_folder))
            html = render_template(
                "gym_offline.html",
                **context,
                offline=True,
                css="\n".join((static / name).read_text(encoding="utf-8") for name in ("training.css", "gym.css")),
                script=(static / "gym.js").read_text(encoding="utf-8"),
            )
            return Response(html, headers={"Content-Disposition": f'attachment; filename="gym-{day}.html"'})
        return render_template("gym.html", **context)
