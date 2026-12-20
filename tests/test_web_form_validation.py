import re
from datetime import date, timedelta
from unittest.mock import Mock

import pytest
from web_helpers import field, submit

from garmin_train.handlers.web.constants.chat import CHAT_MESSAGE_LIMIT
from garmin_train.models.calendar import week_start
from garmin_train.services.planning import calendar as planning

pytestmark = pytest.mark.usefixtures("no_garmin")


def test_preferences_keep_checkbox_presence_semantics(client):
    response = submit(client, "/settings", theme="dark", pounds="0", auto="false")
    assert re.search(r'<input[^>]*name="pounds" checked', response.text)
    assert re.search(r'<input[^>]*name="auto" checked', response.text)

    rejected = submit(client, "/settings", theme="bright")
    assert rejected.status_code == 400
    assert "Выбери оформление из списка." in rejected.text
    assert 'data-theme="dark"' in client.get("/settings").text


def test_schedule_preserves_repeated_values_and_rejects_empty_selection(client, calendar, library):
    assert submit(
        client, "/settings/schedule", weekday=["fri", "mon", "fri"], program=["legs", "back", "legs"]
    ).status_code == 200
    saved = ([0, 4], ["legs", "back"])
    days, choices = planning.calendar_defaults(calendar, library)
    assert (days, list(choices)) == saved

    rejected = submit(client, "/settings/schedule", weekday=["wed"])
    assert rejected.status_code == 400
    assert "Выбери дни недели и хотя бы одну программу из списка." in rejected.text
    days, choices = planning.calendar_defaults(calendar, library)
    assert (days, list(choices)) == saved


def test_garmin_validation_does_not_display_credentials_or_submit_blank_mfa(client, monkeypatch):
    api = Mock()
    api.client.login.return_value = ("needs_mfa", {"challenge": "private-state"})
    monkeypatch.setattr("garmin_train.repository.garmin.garmin.Garmin", lambda: api)
    rejected = submit(client, "/settings/garmin", email=" ", password="private-password")
    assert rejected.status_code == 400
    assert "Введи почту и пароль Garmin." in rejected.text
    assert "private-password" not in rejected.text
    api.client.login.assert_not_called()

    pending = submit(client, "/settings/garmin", email=" dummy@example.org ", password=" dummy-password ")
    assert "Код подтверждения" in pending.text
    api.client.login.assert_called_once_with("dummy@example.org", " dummy-password ", return_on_mfa=True)
    invalid = submit(client, "/settings/garmin", code=" \t ")
    assert invalid.status_code == 401
    assert "Garmin отклонил вход." in invalid.text
    assert "private-state" not in invalid.text
    expired = submit(client, "/settings/garmin", code="1234")
    assert expired.status_code == 400
    assert "Время для ввода кода истекло." in expired.text
    api.resume_login.assert_not_called()


@pytest.mark.parametrize("values, message", [
    ({"week": "1709164800"}, "Укажи корректную дату."),
    ({"start": "2024-02-29"}, "Укажи корректную дату."),
    ({"week": "1999-12-31"}, "Выбери дату с 2000 по 9998 год."),
    ({"week": "9999-01-01"}, "Выбери дату с 2000 по 9998 год."),
])
def test_invalid_sync_dates_keep_localized_html_errors(client, values, message):
    response = submit(client, "/sync", **values)
    assert response.status_code == 400
    assert response.headers["content-type"].startswith("text/html")
    assert message in response.text


def test_sync_keeps_iso_week_and_basic_date_formats(client):
    response = submit(client, "/sync", start="20240229", end="2024-W09-4", auto="1")
    assert response.status_code == 204


def test_invalid_chat_keeps_trimmed_and_truncated_draft(client):
    draft = "Я" * CHAT_MESSAGE_LIMIT
    response = submit(client, "/coach/chat", message=f" {draft}НЕ ВОЙДЁТ ")
    assert response.status_code == 400
    assert f">{draft}</textarea>" in response.text
    assert "НЕ ВОЙДЁТ" not in response.text


def test_gym_does_not_treat_truthy_text_as_confirmation(client, calendar, library):
    day = date.today() + timedelta(days=1)
    planning.save_week(calendar, library, week_start(day), {day: "back"})
    path = f"/gym?day={day}"
    version = field(client.get(path), "version")
    response = submit(client, path, version=version, confirm="true")
    assert response.status_code == 400
    assert "Проверь актуальный план и подтверди отправку." in response.text
