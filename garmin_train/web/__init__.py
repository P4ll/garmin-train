from secrets import compare_digest, token_urlsafe
from sqlite3 import Error as SQLiteError

from flask import Flask, abort, g, render_template, request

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

_DAYS = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье")


def create_app(root):
    app = Flask("garmin_train")
    app.config.update(
        SECRET_KEY=token_urlsafe(32),
        TRUSTED_HOSTS=["127.0.0.1"],
        MAX_CONTENT_LENGTH=64 * 1024,
        SESSION_COOKIE_SAMESITE="Strict",
    )
    csrf = token_urlsafe(32)
    app.jinja_env.globals.update(csrf=csrf, day_names=_DAYS)
    app.jinja_env.filters["kg"] = lambda value: f"{value:g}".replace(".", ",")
    app.jinja_env.filters["display_weight"] = lambda value: (
        f"{round(value / 0.45359237, 2) if g.settings.get('pounds') else value:g}".replace(".", ",")
    )

    schedule = Calendar(root)
    history = Journal(root)
    settings.register(app, root, schedule)
    journal.register(app, root)
    calendar.register(app, schedule)
    programs.register(app, root)
    gym.register(app, root, schedule, history)
    chat.register(app, root, schedule, history)
    week.register(app, root, schedule, history)
    workouts.register(app, root, history)
    sync.register(app, root, history)

    @app.before_request
    def local_request():
        g.language_token = language.set("ru")
        if request.method == "POST" and not compare_digest(
            request.form.get("csrf", "").encode(), csrf.encode()
        ):
            abort(403)
        if request.endpoint != "static":
            g.settings = preferences.preferences(root)

    @app.context_processor
    def display_options():
        options = g.get("settings", {})
        return {
            "weight_unit": "фунт." if options.get("pounds") else "кг",
            "theme": options.get("theme", "auto"),
        }

    @app.teardown_request
    def reset_language(_error):
        if (token := g.pop("language_token", None)) is not None:
            language.reset(token)

    @app.after_request
    def protect_local_data(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.errorhandler(ValueError)
    def invalid(error):
        return render_template("error.html", message=str(error)), 400

    @app.errorhandler(OSError)
    @app.errorhandler(SQLiteError)
    def storage_error(error):
        return render_template("error.html", message=f"Не удалось открыть локальные данные: {error}"), 503

    return app
