from secrets import token_urlsafe

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context
from jinja2.runtime import Context
from starlette.datastructures import MutableHeaders
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from garmin_train.errors import (
    ApplicationError,
    InputError,
    StorageError,
    UpstreamError,
)
from garmin_train.handlers.web import (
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
from garmin_train.handlers.web.common import STATIC, render_error
from garmin_train.handlers.web.constants.calendar import DAY_NAMES
from garmin_train.handlers.web.dependencies import (
    WebState,
    checked_form,
    display_preferences,
)
from garmin_train.i18n import language
from garmin_train.services.workspace import Workspace


class _LocalRequests:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        remaining = 64 * 1024

        async def limited_receive() -> Message:
            nonlocal remaining
            message = await receive()
            remaining -= len(message.get("body", b""))
            if remaining < 0:
                raise HTTPException(413)
            return message

        async def protected_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
                headers["Content-Security-Policy"] = (
                    "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'"
                )
                headers["X-Content-Type-Options"] = "nosniff"
            await send(message)

        token = language.set("ru")
        try:
            await self.app(scope, limited_receive, protected_send)
        finally:
            language.reset(token)


def _kg(value: float) -> str:
    return f"{value:g}".replace(".", ",")


@pass_context
def _display_weight(context: Context, value: float) -> str:
    return _kg(round(value / 0.45359237, 2) if context["preferences"].get("pounds") else value)


def create_app(workspace: Workspace) -> FastAPI:
    app = FastAPI(
        openapi_url=None,
        dependencies=[Depends(checked_form), Depends(display_preferences)],
    )
    app.state.workspace = workspace
    app.state.web = WebState()
    app.add_middleware(SessionMiddleware, secret_key=token_urlsafe(32), same_site="strict", max_age=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])
    app.add_middleware(_LocalRequests)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    csrf = token_urlsafe(32)
    templates = Jinja2Templates(directory=STATIC.with_name("templates"))
    templates.env.globals.update(csrf=csrf, day_names=DAY_NAMES)
    templates.env.filters.update(kg=_kg, display_weight=_display_weight)
    app.state.csrf = csrf.encode()
    app.state.templates = templates

    @app.exception_handler(ApplicationError)
    def application_error(request: Request, error: ApplicationError) -> Response:
        return render_error(request, error)

    @app.exception_handler(ValueError)
    def invalid(request: Request, _error: ValueError) -> Response:
        return render_error(request, InputError())

    def storage_error(request: Request, _error: Exception) -> Response:
        return render_error(request, StorageError())

    def upstream_error(request: Request, _error: Exception) -> Response:
        return render_error(request, UpstreamError())

    for error in workspace.garmin.errors:
        if not issubclass(error, ApplicationError):
            app.add_exception_handler(error, upstream_error)
    storage_errors: tuple[type[Exception], ...] = (OSError, *workspace.journal.errors)
    for error in storage_errors:
        if not issubclass(error, ApplicationError):
            app.add_exception_handler(error, storage_error)

    _register_routes(app)
    app.state.path_keys = {
        route.name: route.param_convertors for route in app.routes if isinstance(route, (Route, Mount))
    }
    return app


def _register_routes(app: FastAPI) -> None:
    app.get("/settings")(settings.settings)
    app.post("/settings")(settings.save_settings)
    app.post("/settings/schedule")(settings.save_schedule)
    app.post("/settings/garmin")(settings.login_garmin)
    app.post("/settings/chatgpt")(settings.login_chatgpt)
    app.post("/settings/backup")(settings.database_backup)

    app.get("/journal")(journal.journal)
    app.get("/workouts/{activity_id:int}")(journal.workout_detail)
    app.post("/workouts/{activity_id:int}/effort/{number:int}")(journal.save_workout_effort)
    app.get("/progress")(journal.progress_view)

    app.get("/month")(calendar.month)
    app.post("/week/move")(calendar.move_workout)
    app.post("/week/unlink")(calendar.unlink_workout)

    app.get("/programs")(programs.programs_list)
    app.api_route("/programs/new", methods=["GET", "POST"])(programs.program_new)
    app.api_route("/programs/{filename}/edit", methods=["GET", "POST"])(programs.program_edit)
    app.get("/programs/{filename}/duplicate")(programs.program_duplicate)

    app.api_route("/gym", methods=["GET", "POST"])(gym.gym)

    app.get("/coach/history")(chat.chat_history)
    app.api_route("/coach/chat", methods=["GET", "POST"])(chat.coach_chat)

    app.get("/")(week.home)
    app.get("/calendar")(week.index)
    app.post("/week")(week.save_week)
    app.post("/link")(week.link_workout)
    app.post("/coach/plan")(week.save_coach_plan)
    app.post("/steps")(week.save_steps)

    app.get("/exercises/search")(workouts.search_exercises)
    app.post("/workouts/{activity_id:int}/rename")(workouts.rename_workout)
    app.api_route("/workouts/{activity_id:int}/edit", methods=["GET", "POST"])(workouts.edit_activity)
    app.api_route("/restore", methods=["GET", "POST"])(workouts.undo_edit)

    app.post("/sync")(sync.sync_garmin)
