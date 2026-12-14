from pathlib import Path
from secrets import compare_digest, token_urlsafe
from sqlite3 import Error as SQLiteError
from typing import cast

from flask import Flask, Response, abort, g, render_template, request

from garmin_train.i18n import language
from garmin_train.repositories import preferences
from garmin_train.repositories.calendar import Calendar
from garmin_train.repositories.journal import Journal
from garmin_train.web import (
    calendar,
    chat,
    gym,
    journal,
    programs,
    settings,
    sync,
    week,
    workouts,
)
from garmin_train.web.constants.calendar import DAY_NAMES


def create_app(root: Path) -> Flask:
    app = Flask("garmin_train")
    app.config.update(
        SECRET_KEY=token_urlsafe(32),
        TRUSTED_HOSTS=["127.0.0.1"],
        MAX_CONTENT_LENGTH=64 * 1024,
        SESSION_COOKIE_SAMESITE="Strict",
    )
    csrf = token_urlsafe(32)
    app.jinja_env.globals.update(csrf=csrf, day_names=DAY_NAMES)

    @app.template_filter()
    def kg(value: float) -> str:
        return f"{value:g}".replace(".", ",")

    @app.template_filter()
    def display_weight(value: float) -> str:
        options = cast(preferences.Preferences, g.settings)
        return f"{round(value / 0.45359237, 2) if options.get('pounds') else value:g}".replace(".", ",")

    schedule = Calendar(root)
    history = Journal(root)
    settings.register(app, root, schedule)
    journal.register(app, root, schedule, history)
    calendar.register(app, schedule)
    programs.register(app, root)
    gym.register(app, root, schedule, history)
    chat.register(app, root, schedule, history)
    week.register(app, root, schedule, history)
    workouts.register(app, root, history)
    sync.register(app, root, history)

    @app.before_request
    def local_request() -> None:
        g.language_token = language.set("ru")
        if request.method == "POST" and not compare_digest(
            request.form.get("csrf", "").encode(), csrf.encode()
        ):
            abort(403)
        if request.endpoint != "static":
            g.settings = preferences.preferences(root)

    @app.context_processor
    def display_options() -> dict[str, str]:
        options = cast(preferences.Preferences, g.get("settings", {}))
        return {
            "weight_unit": "фунт." if options.get("pounds") else "кг",
            "theme": options.get("theme", "auto"),
        }

    @app.teardown_request
    def reset_language(_error: BaseException | None) -> None:
        if (token := g.pop("language_token", None)) is not None:
            language.reset(token)

    @app.after_request
    def protect_local_data(response: Response) -> Response:
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.errorhandler(ValueError)
    def invalid(error: ValueError) -> tuple[str, int]:
        return render_template("error.html", message=str(error)), 400

    @app.errorhandler(OSError)
    @app.errorhandler(SQLiteError)
    def storage_error(error: OSError | SQLiteError) -> tuple[str, int]:
        return render_template("error.html", message=f"Не удалось открыть локальные данные: {error}"), 503

    return app
