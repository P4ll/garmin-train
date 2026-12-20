from datetime import date

from fastapi import HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from garmin_train.actions.chat import ask_coach
from garmin_train.errors import ApplicationError, ConflictError, InputError
from garmin_train.handlers.web.common import error_status, render, url_for
from garmin_train.handlers.web.constants.chat import (
    CHAT_HISTORY_LIMIT,
    CHAT_MESSAGE_LIMIT,
)
from garmin_train.handlers.web.dependencies import (
    AssistantDep,
    Fields,
    StateDep,
    WorkspaceDep,
)


def chat_history(request: Request, assistant: AssistantDep) -> Response:
    return render(request, "chat_history.html", chats=assistant.conversations())


def coach_chat(request: Request, form: Fields, workspace: WorkspaceDep, state: StateDep) -> Response:
    if form.get("action") == "clear":
        request.session.pop("chat", None)
        return RedirectResponse(url_for(request, "coach_chat"), 303)
    key = form.get("chat", request.query_params.get("chat", request.session.get("chat", "")))
    chat_messages = workspace.assistant.messages(key) if key else []
    if key and not chat_messages:
        raise HTTPException(404)
    draft = form.get("message", "").strip()

    context = {
        "messages": chat_messages, "limit": CHAT_MESSAGE_LIMIT, "chat": key, "draft": draft[:CHAT_MESSAGE_LIMIT],
    }

    if request.method == "GET":
        return render(request, "coach_chat.html", **context, error=None)

    def invalid(error: ApplicationError) -> Response:
        return render(request, "coach_chat.html", error_status(error), **context, error=str(error))

    if not 0 < len(draft) <= CHAT_MESSAGE_LIMIT:
        return invalid(InputError("Введи вопрос до {limit} символов.", limit=CHAT_MESSAGE_LIMIT))
    if not state.chat_lock.acquire(blocking=False):
        return invalid(ConflictError("Тренер ещё отвечает в другой вкладке. Повтори после ответа."))
    try:
        key = ask_coach(workspace, key, chat_messages[-(CHAT_HISTORY_LIMIT - 2) :], draft, date.today())
    except ApplicationError as exc:
        return invalid(exc)
    finally:
        state.chat_lock.release()
    request.session["chat"] = key
    return RedirectResponse(url_for(request, "coach_chat", chat=key, _anchor="chat-latest"), 303)
