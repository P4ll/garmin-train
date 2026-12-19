from datetime import date
from threading import Lock

from flask import abort, redirect, render_template, request, session, url_for
from flask.typing import ResponseReturnValue

from garmin_train.actions.chat import ask_coach
from garmin_train.actions.workspace import Workspace
from garmin_train.handlers.web.constants.chat import (
    CHAT_HISTORY_LIMIT,
    CHAT_MESSAGE_LIMIT,
)


class ChatViews:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self.chat_lock = Lock()

    def chat_history(self) -> str:
        return render_template("chat_history.html", chats=self.workspace.assistant.conversations())

    def coach_chat(self) -> ResponseReturnValue:
        if request.method == "POST" and request.form.get("action") == "clear":
            session.pop("chat", None)
            return redirect(url_for("coach_chat"), 303)
        key = request.form.get("chat", request.args.get("chat", session.get("chat", "")))
        chat_messages = self.workspace.assistant.messages(key) if key else []
        if key and not chat_messages:
            abort(404)
        draft = request.form.get("message", "").strip()

        context = {
            "messages": chat_messages, "limit": CHAT_MESSAGE_LIMIT, "chat": key, "draft": draft[:CHAT_MESSAGE_LIMIT],
        }

        if request.method == "GET":
            return render_template("coach_chat.html", **context, error=None)
        if not 0 < len(draft) <= CHAT_MESSAGE_LIMIT:
            return render_template("coach_chat.html", **context, error=f"Введи вопрос до {CHAT_MESSAGE_LIMIT} символов."), 400
        if not self.chat_lock.acquire(blocking=False):
            return render_template("coach_chat.html", **context, error="Тренер ещё отвечает в другой вкладке. Повтори после ответа."), 409
        try:
            key = ask_coach(self.workspace, key, chat_messages[-(CHAT_HISTORY_LIMIT - 2) :], draft, date.today())
        except ValueError as exc:
            return render_template("coach_chat.html", **context, error=str(exc)), 502
        finally:
            self.chat_lock.release()
        session["chat"] = key
        return redirect(url_for("coach_chat", chat=key, _anchor="chat-latest"), 303)
