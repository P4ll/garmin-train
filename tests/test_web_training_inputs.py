from datetime import date, timedelta

import pytest
from web_helpers import field

from garmin_train.models.calendar import week_start
from garmin_train.services.planning import calendar as planning

pytestmark = pytest.mark.usefixtures("no_garmin")


@pytest.mark.parametrize(("path", "message"), [
    ("/link", "Выбери тренировку Garmin из списка."),
    ("/week/unlink", "Выбери существующую тренировку Garmin."),
])
def test_fractional_activity_token_returns_localized_html(client, path, message):
    response = client.post(path, data={
        "csrf": field(client.get("/"), "csrf"), "day": "2026-12-07", "activity": "71.0",
    })

    assert response.status_code == 400
    assert response.headers["content-type"].startswith("text/html")
    assert message in response.text


@pytest.mark.parametrize("invalid", ["0", "1e999", "NaN"])
def test_invalid_weight_step_does_not_replace_other_steps(client, calendar, library, journal, tmp_path, invalid):
    day = date.today() + timedelta(days=7)
    program = tmp_path / "upper.txt"
    program.write_text("# Верх\nЖим — 2 подхода\nТяга — 3 подхода\n", encoding="utf-8")
    planning.save_week(calendar, library, week_start(day), {day: str(program)})
    page = client.get("/calendar", params={"week": day, "day": day})
    form = {"csrf": field(page, "csrf"), "day": day, "program": str(program)}
    assert client.post("/steps", data=form | {"1": "2,5", "2": "5"}).status_code == 303

    response = client.post("/steps", data=form | {"1": "10", "2": invalid})

    assert response.status_code == 400
    assert "Шаг веса должен быть положительным числом" in response.text
    assert journal.weight_steps(str(program)) == {"Жим": 2.5, "Тяга": 5}


@pytest.mark.parametrize("path", ["/journal", "/progress"])
@pytest.mark.parametrize("invalid", ["1765065600", "2026-12-07T00:00:00"])
def test_date_filters_redisplay_non_date_values(client, path, invalid):
    response = client.get(path, params={"date_from": invalid, "date_to": "2026-12-09"})

    assert response.status_code == 400
    assert "Укажи даты в формате ГГГГ-ММ-ДД." in response.text
    assert field(response, "date_from") == invalid
    assert field(response, "date_to") == "2026-12-09"


def test_move_requires_a_calendar_date_not_a_timestamp(client, calendar, library):
    source = date(2026, 12, 7)
    planning.save_week(calendar, library, source, {source: "back"})
    page = client.get("/calendar", params={"week": source, "day": source})
    response = client.post("/week/move", data={
        "csrf": field(page, "csrf"), "version": field(page, "version"), "day": source, "target": "1765065600",
    })

    assert response.status_code == 400
    assert "Выбери дату с 2000 по 9998 год." in response.text
    assert calendar.week(source)[0].day == source


def test_whole_decimal_page_does_not_pass_as_an_integer(client):
    response = client.get("/journal?page=1.0")

    assert response.status_code == 400
    assert 'action="/journal"' in response.text
    assert "Укажи положительный номер страницы." in response.text
