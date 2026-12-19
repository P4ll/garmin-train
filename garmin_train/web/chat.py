from datetime import date
from threading import Lock

from flask import Flask, abort, redirect, render_template, request, session, url_for
from flask.typing import ResponseReturnValue

from garmin_train.application.chat import ask_coach
from garmin_train.application.workspace import Workspace
from garmin_train.web.constants.chat import CHAT_HISTORY_LIMIT, CHAT_MESSAGE_LIMIT


def register(app: Flask, workspace: Workspace) -> None:
    chat_lock = Lock()

    @app.get("/coach/history")
    def chat_history() -> str:
        return render_template("chat_history.html", chats=workspace.assistant.conversations())

    @app.route("/coach/chat", methods=["GET", "POST"])
    def coach_chat() -> ResponseReturnValue:
        if request.method == "POST" and request.form.get("action") == "clear":
            session.pop("chat", None)
            return redirect(url_for("coach_chat"), 303)
        key = request.form.get("chat", request.args.get("chat", session.get("chat", "")))
        chat_messages = workspace.assistant.messages(key) if key else []
        if key and not chat_messages:
            abort(404)
        draft = request.form.get("message", "").strip()

        def render_chat(error: str | None = None, status: int = 200) -> tuple[str, int]:
            return render_template(
                "coach_chat.html",
                messages=chat_messages,
                limit=CHAT_MESSAGE_LIMIT,
                chat=key,
                draft=draft[:CHAT_MESSAGE_LIMIT],
                error=error,
            ), status

        if request.method == "GET":
            return render_chat()
        if not 0 < len(draft) <= CHAT_MESSAGE_LIMIT:
            return render_chat(f"Введи вопрос до {CHAT_MESSAGE_LIMIT} символов.", 400)
        if not chat_lock.acquire(blocking=False):
            return render_chat("Тренер ещё отвечает в другой вкладке. Повтори после ответа.", 409)
        try:
            key = ask_coach(workspace, key, chat_messages[-(CHAT_HISTORY_LIMIT - 2) :], draft, date.today())
        except ValueError as exc:
            return render_chat(str(exc), 502)
        finally:
            chat_lock.release()
        session["chat"] = key
        return redirect(url_for("coach_chat", chat=key, _anchor="chat-latest"), 303)
