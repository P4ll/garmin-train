import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from html import unescape

import pytest
from web_helpers import field

from garmin_train.models.calendar import Slot, week_start
from garmin_train.repository.sqlite.journal import Journal
from garmin_train.services.planning import calendar as planning


def _record(root, day, activity, title):
    log = {"date": str(day), "activity_id": activity, "program": title, "sets": [[1, "Тяга", 10, 40, None]]}
    Journal(root).save(activity, log)
    return log


def _action(client, route, day):
    page = client.get("/", params={"week": day, "day": day})
    assert page.status_code == 200
    form = re.search(rf'<form\b(?=[^>]*method="post")[^>]*action="{route}"[^>]*>(.*?)</form>', page.text, re.DOTALL)
    assert form is not None, f"Missing POST form for {route}"
    return dict(re.findall(r'<input\b(?=[^>]*type="hidden")(?=[^>]*name="(\w+)")[^>]*value="([^"]+)"', form[1]))


def test_calendar_confirms_proposed_days_without_opening_editor(client, calendar):
    monday = week_start(date.today()) + timedelta(days=7)
    calendar.save_schedule(["mon", "fri"], ["back", "legs"])
    proposal = (Slot(monday, "back"), Slot(monday + timedelta(days=4), "legs"))
    page = client.get("/calendar", params={"week": monday})
    values = {str(slot.day): field(page, str(slot.day)) for slot in proposal}

    form = {key: field(page, key) for key in ("csrf", "week", "week_version")}
    saved = client.post("/week", data=form | values)

    assert saved.status_code == 303
    assert calendar.week(monday) == proposal
    assert client.post("/week", data=form | {str(monday): "legs"}).status_code == 409
    assert calendar.week(monday) == proposal


def test_stale_week_and_link_forms_cannot_replace_replanned_workout(client, calendar, tmp_path, library):
    monday = week_start(date.today()) - timedelta(days=7)
    planning.save_week(calendar, library, monday, {monday: "back"})
    _record(tmp_path, monday, 71, "Спина")
    edit = client.get("/calendar", params={"week": monday, "edit": 1})
    form = {key: field(edit, key) for key in ("csrf", "week", "week_version")}
    link = _action(client, "/link", monday)
    planning.save_week(calendar, library, monday, {monday: "legs"})

    assert client.post("/week", data=form | {str(monday): "back"}).status_code == 409
    assert client.post("/link", data=link | {"activity": 71}).status_code == 409
    assert calendar.week(monday) == (Slot(monday, "legs"),)


def test_library_previews_replacement_without_losing_other_days(client, calendar, library):
    monday = week_start(date.today()) + timedelta(days=7)
    friday = monday + timedelta(days=4)
    planning.save_week(calendar, library, monday, {monday: "back", friday: "legs"})

    preview = client.get("/calendar", params={"week": friday, "program": "shulders.txt"})

    assert preview.status_code == 200
    assert "Вместо «Ноги»" in preview.text
    assert calendar.week(monday) == (Slot(monday, "back"), Slot(friday, "legs"))
    assignments = {}
    for day, options in re.findall(r'<select[^>]+name="([0-9-]+)"[^>]*>(.*?)</select>', preview.text, re.DOTALL):
        if selected := re.search(r'<option\b(?=[^>]*\bselected\b)[^>]*value="([^"]+)"', options):
            assignments[day] = unescape(selected[1])
    saved = client.post("/week", data={
        "csrf": field(preview, "csrf"), "week": field(preview, "week"),
        "week_version": field(preview, "week_version"), **assignments,
    })
    assert saved.status_code == 303
    assert calendar.week(monday) == (Slot(monday, "back"), Slot(friday, "shulders"))


def test_library_requires_known_filename_and_day_without_recording(client, calendar, tmp_path):
    today = date.today()
    outside = tmp_path / "other.txt"
    outside.write_text("# Сторонняя программа\nТяга — 3 подхода\n", encoding="utf-8")
    assert client.get("/calendar", params={"week": today, "program": str(outside)}).status_code == 400

    _record(tmp_path, today, 21, "Утренняя тренировка")
    assert client.get("/calendar", params={"week": today, "program": "back.txt"}).status_code == 400
    assert calendar.week(week_start(today)) == ()


def test_month_reports_saved_plan_linked_status_and_separate_local_facts(client, tmp_path, calendar, library, journal):
    thursday = date(2024, 2, 29)
    wednesday = thursday - timedelta(days=1)
    planning.save_week(calendar, library, week_start(thursday), {wednesday: "legs", thursday: "back"})
    _record(tmp_path, thursday, 4, "Тяги <после работы>")
    _record(tmp_path, thursday, 5, "Вторая тренировка")
    _record(tmp_path, thursday + timedelta(days=1), 6, "Уже март")
    planning.link_activity(calendar, journal, wednesday, 4)

    page = client.get("/month?month=2024-02")

    assert page.status_code == 200
    assert re.findall(r'datetime="2024-02-(\d\d)"', page.text) == [f"{day:02}" for day in range(1, 30)]
    assert 'href="/month?month=2024-01"' in page.text
    assert 'href="/month?month=2024-03"' in page.text
    day_link = re.search(r'href="([^"]+\?week=2024-02-29&amp;day=2024-02-29#day-2024-02-29)"', page.text)
    assert day_link is not None
    assert "Февраль 2024" in page.text
    assert "Выполнено: Ноги" in page.text
    assert "План: Спина" in page.text
    assert "Факт: 2" in page.text
    assert 'href="/workouts/4">Тяги &lt;после работы&gt;' in page.text
    assert 'href="/workouts/5">Вторая тренировка' in page.text
    assert "Уже март" not in page.text
    assert "form-action 'self'" in page.headers["Content-Security-Policy"]

    week = client.get(unescape(day_link[1]))
    assert week.status_code == 200
    assert "Факт Тяги &lt;после работы&gt;" in " ".join(re.sub(r"<[^>]+>", " ", week.text).split())
    assert 'href="/workouts/4/edit"' in week.text
    assert 'href="/workouts/4"' in week.text


@pytest.mark.parametrize("month", ["", "2024-2", "2024-13", "2024-02-29", "1999-12", "9999-01"])
def test_month_rejects_invalid_navigation(client, month):
    assert client.get("/month", params={"month": month}).status_code == 400


def test_month_wraps_year_and_disables_out_of_range_navigation(client):
    assert 'href="/month?month=2025-01"' in client.get("/month?month=2024-12").text
    first = client.get("/month?month=2000-01")
    last = client.get("/month?month=9998-12")
    assert first.status_code == last.status_code == 200
    assert "Предыдущий месяц" not in first.text
    assert 'href="/month?month=2000-02"' in first.text
    assert "Следующий месяц" not in last.text
    assert 'href="/month?month=9998-11"' in last.text
    assert "пока нет подтверждённого плана" in first.text


def test_move_across_weeks_does_not_restore_source_proposal(client, calendar, library):
    source = week_start(date.today()) + timedelta(days=7)
    target = source + timedelta(days=9)
    planning.save_week(calendar, library, source, {source: "back"})
    planning.save_week(calendar, library, week_start(target), {target + timedelta(days=1): "legs"})
    action = _action(client, "/week/move", source)
    assert action["day"] == str(source)

    moved = client.post("/week/move", data={**action, "target": target}, follow_redirects=True)

    assert moved.history[0].status_code == 303
    assert moved.url.params.get("day") == str(target)
    assert "Тренировка перенесена" in moved.text
    assert f'href="/gym?day={target}"' in moved.text
    assert calendar.week(source) == ()
    assert calendar.week(week_start(target)) == (Slot(target, "back"), Slot(target + timedelta(days=1), "legs"))
    old_week = client.get("/", params={"week": source})
    assert "Нет запланированных занятий" in old_week.text
    assert "Предложение на неделю" not in old_week.text
    assert 'action="/week/move"' not in old_week.text
    assert client.post("/week/move", data={**action, "target": target + timedelta(days=2)}).status_code == 409


@pytest.mark.parametrize(("target", "status"), [
    pytest.param("2024-02-30", 400, id="invalid-date"),
    pytest.param("2024-02-26", 400, id="same-day"),
    pytest.param("2024-03-04", 409, id="occupied"),
])
def test_rejected_move_keeps_both_weeks(client, calendar, target, status, library):
    source = date(2024, 2, 26)
    occupied = date(2024, 3, 4)
    planning.save_week(calendar, library, source, {source: "back"})
    planning.save_week(calendar, library, occupied, {occupied: "legs"})
    action = _action(client, "/week/move", source)

    response = client.post("/week/move", data={**action, "target": target})

    assert response.status_code == status
    if status == 409:
        assert "уже запланирована" in response.text
    assert calendar.week(source) == (Slot(source, "back"),)
    assert calendar.week(occupied) == (Slot(occupied, "legs"),)


def test_move_rejects_unverified_or_changed_source(client, tmp_path, calendar, library, journal):
    source = week_start(date.today()) + timedelta(days=7)
    occupied = source + timedelta(days=7)
    free = occupied + timedelta(days=1)
    planning.save_week(calendar, library, source, {source: "back"})
    planning.save_week(calendar, library, occupied, {occupied: "legs"})
    action = _action(client, "/week/move", source)
    assert client.post("/week/move", data={"day": source, "target": free, "version": action["version"]}).status_code == 403
    assert calendar.week(source) == (Slot(source, "back"),)
    assert calendar.week(occupied) == (Slot(occupied, "legs"),)

    planning.save_week(calendar, library, source, {source: "back"})  # Replaced even though the program label is unchanged.
    assert client.post("/week/move", data={**action, "target": free}).status_code == 409
    action = _action(client, "/week/move", source)
    _record(tmp_path, date.today(), 71, "Спина")
    planning.link_activity(calendar, journal, source, 71)
    assert client.post("/week/move", data={**action, "target": free}).status_code == 409
    assert calendar.week(source) == (Slot(source, "back", 71),)
    assert calendar.week(occupied) == (Slot(occupied, "legs"),)


def test_unlink_checks_exact_confirmation_and_keeps_garmin_logs(client, tmp_path, calendar, library, journal):
    day = week_start(date.today()) - timedelta(days=7)
    actual = day + timedelta(days=2)
    planning.save_week(calendar, library, day, {day: "back"})
    first = _record(tmp_path, actual, 71, "Спина")
    second = _record(tmp_path, actual, 72, "Утренняя тренировка")
    planning.link_activity(calendar, journal, day, 71)
    action = _action(client, "/week/unlink", day)
    assert action["activity"] == "71"
    assert client.post("/week/unlink", data={"day": day, "activity": 71}).status_code == 403
    assert client.post("/week/unlink", data={**action, "activity": 2**63}).status_code == 400
    assert client.post("/week/unlink", data={**action, "activity": 72}).status_code == 409

    unlinked = client.post("/week/unlink", data=action, follow_redirects=True)
    assert unlinked.history[0].status_code == 303
    assert "Отметка снята" in unlinked.text
    assert '<option value="71"' in unlinked.text
    assert calendar.week(day) == (Slot(day, "back"),)

    planning.link_activity(calendar, journal, day, 71)
    assert client.post("/week/unlink", data=action).status_code == 409
    assert calendar.week(day) == (Slot(day, "back", 71),)
    assert Journal(tmp_path).read(71) == first
    assert Journal(tmp_path).read(72) == second


def test_existing_schedule_can_move_without_reloading_program_files(client, tmp_path, calendar):
    day = week_start(date.today()) + timedelta(days=7)
    with closing(sqlite3.connect(tmp_path / "training.sqlite3")) as db, db:
        db.execute("""create table calendar_slots (
            day text primary key not null, program text not null, title text not null,
            activity_id integer unique, activity_day text
        )""")
        db.execute("insert into calendar_slots (day, program, title) values (?, ?, ?)",
                   (str(day), "retired-program", "Старая программа"))
    action = _action(client, "/week/move", day)
    target = day + timedelta(days=7)

    assert client.post("/week/move", data={**action, "target": target}).status_code == 303
    assert calendar.week(day) == ()
    assert calendar.scheduled_workouts(target, target) == {target: ("Старая программа", False)}
