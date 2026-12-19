from secrets import compare_digest, token_urlsafe

from flask import Flask, Response, abort, g, render_template, request

from garmin_train.actions.workspace import Workspace
from garmin_train.handlers.web.calendar import CalendarViews
from garmin_train.handlers.web.chat import ChatViews
from garmin_train.handlers.web.constants.calendar import DAY_NAMES
from garmin_train.handlers.web.gym import GymViews
from garmin_train.handlers.web.journal import JournalViews
from garmin_train.handlers.web.programs import ProgramViews
from garmin_train.handlers.web.settings import SettingsViews
from garmin_train.handlers.web.sync import SyncViews
from garmin_train.handlers.web.week import WeekViews
from garmin_train.handlers.web.workouts import WorkoutViews
from garmin_train.i18n import language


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

    _register_filters(app)
    _register_request_hooks(app, workspace, csrf)
    _register_errors(app, workspace)
    _register_routes(app, workspace)
    return app


def _register_filters(app: Flask) -> None:
    @app.template_filter()
    def kg(value: float) -> str:
        return f"{value:g}".replace(".", ",")

    @app.template_filter()
    def display_weight(value: float) -> str:
        options = g.settings
        return kg(round(value / 0.45359237, 2) if options.get("pounds") else value)


def _register_request_hooks(app: Flask, workspace: Workspace, csrf: str) -> None:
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


def _register_errors(app: Flask, workspace: Workspace) -> None:
    @app.errorhandler(ValueError)
    def invalid(error: ValueError) -> tuple[str, int]:
        return render_template("error.html", message=str(error)), 400

    @app.errorhandler(OSError)
    def storage_error(error: Exception) -> tuple[str, int]:
        return render_template("error.html", message=f"Не удалось открыть локальные данные: {error}"), 503

    for error in workspace.journal.errors:
        app.register_error_handler(error, storage_error)


def _register_routes(app: Flask, workspace: Workspace) -> None:
    settings = SettingsViews(workspace)
    app.get("/settings")(settings.settings)
    app.post("/settings")(settings.save_settings)
    app.post("/settings/schedule")(settings.save_schedule)
    app.post("/settings/garmin")(settings.login_garmin)
    app.post("/settings/chatgpt")(settings.login_chatgpt)
    app.post("/settings/backup")(settings.database_backup)

    journal = JournalViews(workspace)
    app.get("/journal")(journal.journal)
    app.get("/workouts/<int:activity_id>")(journal.workout_detail)
    app.post("/workouts/<int:activity_id>/effort/<int:number>")(journal.save_workout_effort)
    app.get("/progress")(journal.progress_view)

    calendar = CalendarViews(workspace.calendar)
    app.get("/month")(calendar.month)
    app.post("/week/move")(calendar.move_workout)
    app.post("/week/unlink")(calendar.unlink_workout)

    programs = ProgramViews(workspace)
    app.get("/programs")(programs.programs_list)
    app.route("/programs/new", methods=["GET", "POST"])(programs.program_new)
    app.route("/programs/<filename>/edit", methods=["GET", "POST"])(programs.program_edit)
    app.get("/programs/<filename>/duplicate")(programs.program_duplicate)

    gym = GymViews(workspace)
    app.route("/gym", methods=["GET", "POST"])(gym.gym)

    chat = ChatViews(workspace)
    app.get("/coach/history")(chat.chat_history)
    app.route("/coach/chat", methods=["GET", "POST"])(chat.coach_chat)

    week = WeekViews(workspace)
    app.get("/")(week.home)
    app.get("/calendar")(week.index)
    app.post("/week")(week.save_week)
    app.post("/link")(week.link_workout)
    app.post("/coach/plan")(week.save_coach_plan)
    app.post("/steps")(week.save_steps)

    workouts = WorkoutViews(workspace)
    app.get("/exercises/search")(workouts.search_exercises)
    app.post("/workouts/<int:activity_id>/rename")(workouts.rename_workout)
    app.route("/workouts/<int:activity_id>/edit", methods=["GET", "POST"])(workouts.edit_activity)
    app.route("/restore", methods=["GET", "POST"])(workouts.undo_edit)

    sync = SyncViews(workspace)
    app.post("/sync")(sync.sync_garmin)
