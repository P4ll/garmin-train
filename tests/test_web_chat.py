import re
from datetime import date, timedelta
from json import loads

import pytest
from web_helpers import field, make_client, submit

from garmin_train.models.calendar import Slot, week_start
from garmin_train.repository.sqlite.journal import Journal
from garmin_train.services.planning import calendar as planning

pytestmark = pytest.mark.usefixtures("no_garmin")


def test_chatgpt_login_requires_csrf_and_survives_restart(client, tmp_path, openai):
    assert client.post("/settings/chatgpt").status_code == 403
    assert not openai.auth
    openai.authorization()
    assert "Вход в ChatGPT выполнен" in submit(client, "/settings/chatgpt").text
    settings = make_client(tmp_path).get("/settings")
    assert "Сессия сохранена" in settings.text
    assert "Не подключён" not in settings.text


def test_trainer_receives_the_plan_and_only_requested_journal_fields(client, tmp_path, calendar, signed_in, library):
    day = date.today() - timedelta(days=3)
    upcoming = day + timedelta(days=10)
    monday = week_start(upcoming)
    planning.save_week(calendar, library, monday, {upcoming: "chest-arm"})
    Journal(tmp_path).save(
        987654321,
        {
            "activity_id": 987654321,
            "date": str(day),
            "program": "Ноги",
            "notes": "Личная заметка",
            "sets": [[1, "Старое", 8, 20, 15]],
        },
    )
    route = "/coach/chat"
    assert "Чат с тренером" in client.get("/").text
    assert client.get(route).status_code == 200
    assert client.post(route, data={"message": "Без CSRF"}).status_code == 403

    signed_in.reply("<script>Test response</script>", read_journal=True)
    page = submit(client, route, message="Что делать дальше?")

    assert page.status_code == 200
    assert "&lt;script&gt;Test response&lt;/script&gt;" in page.text
    assert "<script>Test response</script>" not in page.text
    question, answer = [request["json"] for request in signed_in.calls if "json" in request]
    assert "Старое" not in str(question)
    sent = str((question, answer))
    assert "Личная заметка" not in sent
    assert "987654321" not in sent
    context, message = question["input"]
    assert message == {"role": "user", "content": "Что делать дальше?"}
    data = loads(context["content"].split("\n", 1)[1])
    assert data["next_workout"]["program"] == "Грудь и руки"
    assert any(row["name"] == "Жим лёжа" for row in data["next_workout"]["exercises"])
    assert "workouts" not in data
    assert loads(answer["input"][-1]["output"]) == {
        "workouts": [
            {"date": str(day), "program": "Ноги", "sets": [{"exercise": "Старое", "reps": 8, "kg": 20}]}
        ],
        "next_offset": None,
    }
    assert calendar.week(monday) == (Slot(upcoming, "chest-arm"),)


def test_chat_can_be_reopened_with_journal_access_after_restart(client, tmp_path, signed_in):
    signed_in.reply("Текст ответа")
    assert "Текст ответа" in submit(client, "/coach/chat", message="Первый вопрос").text
    cleared = submit(client, "/coach/chat", action="clear")
    assert cleared.status_code == 200
    assert field(cleared, "chat") == ""
    assert "Первый вопрос" not in cleared.text
    assert "Текст ответа" not in cleared.text

    restarted = make_client(tmp_path)
    history = restarted.get("/coach/history").text
    assert "Первый вопрос" in history
    link = re.search('href="(/coach/chat[?]chat=[^"]+)"', history)
    assert link, history
    chat = restarted.get(link[1])
    assert "Первый вопрос" in chat.text
    assert "Текст ответа" in chat.text
    signed_in.reply("Продолжение", read_journal=True)
    continued = submit(restarted, "/coach/chat", chat=field(chat, "chat"), message="Другой вопрос")
    assert "Продолжение" in continued.text
    first, followup, continued_answer = [
        request["json"]["input"] for request in signed_in.calls if "json" in request
    ]
    # The plan is fresh context, not part of the persisted conversation.
    for turn in (first, followup):
        assert turn[0]["role"] == "user"
        assert "next_workout" in loads(turn[0]["content"].split("\n", 1)[1])
    assert first[1:] == [{"role": "user", "content": "Первый вопрос"}]
    assert followup[1:] == [
        *first[1:],
        {"role": "assistant", "content": "Текст ответа"},
        {"role": "user", "content": "Другой вопрос"},
    ]
    assert loads(continued_answer[-1]["output"]) == {"workouts": [], "next_offset": None}


@pytest.mark.parametrize("message", [" ", "A" * 2001], ids=["blank", "too-long"])
def test_trainer_rejects_invalid_messages_before_sending(client, signed_in, message):
    response = submit(client, "/coach/chat", message=message)
    assert response.status_code == 400
    assert "Введи вопрос" in response.text
    assert not any("json" in request for request in signed_in.calls)


@pytest.mark.parametrize(("upstream_status", "status", "message"), [
    pytest.param(401, 401, "Повтори coach-login.", id="expired-session"),
    pytest.param(503, 502, "временно недоступна", id="upstream-unavailable"),
])
def test_trainer_chat_keeps_unsent_draft_on_failure(client, signed_in, upstream_status, status, message):
    signed_in.inference(b"", model_status=upstream_status)
    route = "/coach/chat"
    failure = submit(client, route, message="Можно ли перенести тренировку?")
    assert failure.status_code == status
    assert message in failure.text
    assert re.search(r"<textarea[^>]*>Можно ли перенести тренировку[?]</textarea>", failure.text)
    for path in (route, "/coach/history"):
        page = client.get(path)
        assert page.status_code == 200
        assert "Можно ли перенести тренировку?" not in page.text
