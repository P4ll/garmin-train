from secrets import compare_digest, token_urlsafe

from flask import Flask, Response, abort, g, render_template, request

from garmin_train.application.workspace import Workspace
from garmin_train.i18n import language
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


def create_app(workspace: Workspace) -> Flask:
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
        options = g.settings
        return kg(round(value / 0.45359237, 2) if options.get("pounds") else value)

    settings.register(app, workspace)
    journal.register(app, workspace)
    calendar.register(app, workspace.calendar)
    programs.register(app, workspace)
    gym.register(app, workspace)
    chat.register(app, workspace)
    week.register(app, workspace)
    workouts.register(app, workspace)
    sync.register(app, workspace)

    @app.before_request
    def local_request() -> None:
        g.language_token = language.set("ru")
        if request.method == "POST" and not compare_digest(
            request.form.get("csrf", "").encode(), csrf.encode()
        ):
            abort(403)
        if request.endpoint != "static":
            g.settings = workspace.settings.preferences()

    @app.context_processor
    def display_options() -> dict[str, str]:
        options = g.get("settings", {})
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
    def storage_error(error: Exception) -> tuple[str, int]:
        return render_template("error.html", message=f"Не удалось открыть локальные данные: {error}"), 503

    for error in workspace.journal.errors:
        app.register_error_handler(error, storage_error)
    return app
