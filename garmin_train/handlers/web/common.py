from datetime import date
from functools import partial
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse

from garmin_train.actions.plan import valid_activity_id

STATIC = Path(__file__).resolve().parents[2] / "static"


def url_for(request: Request, name: str, *, _anchor: str = "", **values: object) -> str:
    if name == "static":
        values["path"] = values.pop("filename")
    params = {key: values.pop(key) for key in request.app.state.path_keys.get(name, ())}
    path = quote(request.app.url_path_for(name, **params))
    query = urlencode({k: v for k, v in values.items() if v is not None}, safe="/")
    return path + (f"?{query}" if query else "") + (f"#{quote(_anchor)}" if _anchor else "")


def flash(request: Request, message: str, category: str) -> None:
    request.session.setdefault("notices", []).append((category, message))


def render(request: Request, template: str, status_code: int = 200, /, **context: object) -> HTMLResponse:
    preferences = getattr(request.state, "preferences", {})
    context.update(
        preferences=preferences,
        weight_unit="фунт." if preferences.get("pounds") else "кг",
        theme=preferences.get("theme", "auto"),
        notices=request.session.pop("notices", []),
        url_for=partial(url_for, request),
    )
    return request.app.state.templates.TemplateResponse(request, template, context, status_code=status_code)


def require_activity(activity_id: int) -> None:
    if not valid_activity_id(activity_id):
        raise HTTPException(404)


def parse_day(value: str) -> date:
    day = date.fromisoformat(value)
    if not 2000 <= day.year <= 9998:
        raise ValueError("Выбери дату с 2000 по 9998 год.")
    return day
