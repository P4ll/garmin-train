from datetime import date
from functools import partial
from pathlib import Path
from secrets import token_urlsafe
from threading import Lock

from flask import Flask, abort, redirect, render_template, request, session, url_for
from flask.typing import ResponseReturnValue

from garmin_train.application.chat import chat_plan, read_chat_journal
from garmin_train.application.ports import Schedule, TrainingHistory
from garmin_train.repositories import chatgpt, chats
from garmin_train.web.constants.chat import CHAT_HISTORY_LIMIT, CHAT_MESSAGE_LIMIT


def register(app: Flask, root: Path, calendar: Schedule, journal: TrainingHistory) -> None:
    chat_lock = Lock()

    @app.get("/coach/history")
    def chat_history() -> str:
        return render_template("chat_history.html", chats=chats.conversations(root))

    @app.route("/coach/chat", methods=["GET", "POST"])
    def coach_chat() -> ResponseReturnValue:
        if request.method == "POST" and request.form.get("action") == "clear":
            session.pop("chat", None)
            return redirect(url_for("coach_chat"), 303)
        key = request.form.get("chat", request.args.get("chat", session.get("chat", "")))
        chat_messages = chats.messages(root, key) if key else []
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
            turn = (*chat_messages[-(CHAT_HISTORY_LIMIT - 2) :], ("user", draft))
            today = date.today()
            reply = chatgpt.coach_reply(
                root,
                turn,
                context=chat_plan(calendar, journal, today),
                journal_read=partial(read_chat_journal, journal, today),
            )
            key = key or token_urlsafe(16)
            chats.save_turn(root, key, draft, reply)
        except ValueError as exc:
            return render_chat(str(exc), 502)
        finally:
            chat_lock.release()
        session["chat"] = key
        return redirect(url_for("coach_chat", chat=key, _anchor="chat-latest"), 303)
