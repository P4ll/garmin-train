import re
from datetime import date, timedelta

import pytest

from garmin_train import plan
from garmin_train.repositories import files
from garmin_train.web import create_app


@pytest.fixture
def browser(tmp_path):
    app = create_app(tmp_path)
    app.config.update(TESTING=True, SERVER_NAME="127.0.0.1")
    with app.test_client() as client:
        yield client


def _record(root, day, activity, title):
    log = {"date": str(day), "activity_id": activity, "program": title, "sets": [[1, "Тяга", 10, 40, None]]}
    files.save_workout(root, activity, log)
    return log


def _action(browser, route, day):
    page = browser.get("/", query_string={"week": day, "day": day})
    assert page.status_code == 200
    form = re.search(rf'<form method="post" action="{route}"[^>]*>(.*?)</form>', page.text, re.DOTALL)
    assert form is not None
    return dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]+)"', form[1]))


def test_month_reports_saved_plan_linked_status_and_separate_local_facts(browser, tmp_path):
    thursday = date(2024, 2, 29)
    wednesday = thursday - timedelta(days=1)
    plan.save_week(tmp_path, plan.week_start(thursday), {wednesday: "legs", thursday: "back"})
    _record(tmp_path, thursday, 4, "Тяги <после работы>")
    _record(tmp_path, thursday, 5, "Вторая тренировка")
    _record(tmp_path, thursday + timedelta(days=1), 6, "Уже март")
    plan.link_activity(tmp_path, wednesday, 4)

    page = browser.get("/month?month=2024-02")

    assert page.status_code == 200
    assert page.text.count('<time datetime="2024-02-') == 29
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
    assert 'href="/static/calendar.css"' in page.text
    assert "form-action 'self'" in page.headers["Content-Security-Policy"]

    week = browser.get(day_link[1].replace("&amp;", "&"))
    assert '<span class="entry-source">Факт</span> Тяги &lt;после работы&gt;' in week.text
    assert 'href="/workouts/4/edit"' in week.text
    assert 'href="/workouts/4"' in week.text


@pytest.mark.parametrize("month", ["", "2024-2", "2024-13", "2024-02-29", "1999-12", "9999-01"])
def test_month_rejects_invalid_navigation(browser, month):
    assert browser.get("/month", query_string={"month": month}).status_code == 400


def test_month_wraps_year_and_disables_out_of_range_navigation(browser):
    assert 'href="/month?month=2025-01"' in browser.get("/month?month=2024-12").text
    first = browser.get("/month?month=2000-01")
    last = browser.get("/month?month=9998-12")
    assert first.status_code == last.status_code == 200
    assert "Предыдущий месяц" not in first.text
    assert "Следующий месяц" not in last.text
    assert "пока нет подтверждённого плана" in first.text


def test_move_across_weeks_does_not_restore_source_proposal(browser, tmp_path):
    source = plan.week_start(date.today()) + timedelta(days=7)
    target = source + timedelta(days=9)
    plan.save_week(tmp_path, source, {source: "back"})
    plan.save_week(tmp_path, plan.week_start(target), {target + timedelta(days=1): "legs"})
    action = _action(browser, "/week/move", source)
    assert action["day"] == str(source)

    moved = browser.post("/week/move", data={**action, "target": target}, follow_redirects=True)

    assert moved.history[0].status_code == 303
    assert moved.request.args.get("day") == str(target)
    assert "Тренировка перенесена" in moved.text
    assert f'href="/gym?day={target}"' in moved.text
    assert plan.week(tmp_path, source) == ()
    assert plan.week(tmp_path, plan.week_start(target)) == (plan.Slot(target, "back"),
                                                            plan.Slot(target + timedelta(days=1), "legs"))
    old_week = browser.get("/", query_string={"week": source})
    assert "Предложение на неделю" not in old_week.text
    assert 'action="/week/move"' not in old_week.text
    assert browser.post("/week/move", data={**action, "target": target + timedelta(days=2)}).status_code == 409


def test_move_rejects_unverified_occupied_or_changed_source(browser, tmp_path):
    source = plan.week_start(date.today()) + timedelta(days=7)
    occupied = source + timedelta(days=7)
    free = occupied + timedelta(days=1)
    plan.save_week(tmp_path, source, {source: "back"})
    plan.save_week(tmp_path, occupied, {occupied: "legs"})
    action = _action(browser, "/week/move", source)
    assert browser.post("/week/move", data={"day": source, "target": free, "version": action["version"]}).status_code == 403
    assert browser.post("/week/move", data={**action, "target": "2024-02-30"}).status_code == 400
    assert browser.post("/week/move", data={**action, "target": source}).status_code == 400
    collision = browser.post("/week/move", data={**action, "target": occupied})
    assert collision.status_code == 409
    assert "уже запланирована" in collision.text

    plan.save_week(tmp_path, source, {source: "back"})  # Replaced even though the program label is unchanged.
    assert browser.post("/week/move", data={**action, "target": free}).status_code == 409
    action = _action(browser, "/week/move", source)
    _record(tmp_path, date.today(), 71, "Спина")
    plan.link_activity(tmp_path, source, 71)
    assert browser.post("/week/move", data={**action, "target": free}).status_code == 409
    assert plan.week(tmp_path, source) == (plan.Slot(source, "back", 71),)
    assert plan.week(tmp_path, occupied) == (plan.Slot(occupied, "legs"),)


def test_unlink_checks_exact_confirmation_and_keeps_garmin_logs(browser, tmp_path):
    day = plan.week_start(date.today()) - timedelta(days=7)
    actual = day + timedelta(days=2)
    plan.save_week(tmp_path, day, {day: "back"})
    first = _record(tmp_path, actual, 71, "Спина")
    second = _record(tmp_path, actual, 72, "Утренняя тренировка")
    plan.link_activity(tmp_path, day, 71)
    action = _action(browser, "/week/unlink", day)
    assert action["activity"] == "71"
    assert browser.post("/week/unlink", data={"day": day, "activity": 71}).status_code == 403
    assert browser.post("/week/unlink", data={**action, "activity": 2**63}).status_code == 400
    assert browser.post("/week/unlink", data={**action, "activity": 72}).status_code == 409

    unlinked = browser.post("/week/unlink", data=action, follow_redirects=True)
    assert unlinked.history[0].status_code == 303
    assert "Отметка снята" in unlinked.text
    assert '<option value="71"' in unlinked.text
    assert plan.week(tmp_path, day) == (plan.Slot(day, "back"),)

    plan.link_activity(tmp_path, day, 71)
    assert browser.post("/week/unlink", data=action).status_code == 409
    assert plan.week(tmp_path, day) == (plan.Slot(day, "back", 71),)
    assert files.read_workout(tmp_path, 71) == first
    assert files.read_workout(tmp_path, 72) == second


def test_existing_schedule_can_move_without_reloading_program_files(browser, tmp_path):
    day = plan.week_start(date.today()) + timedelta(days=7)
    with files.training_database(tmp_path) as db:
        db.execute("""CREATE TABLE calendar_slots (
            day TEXT PRIMARY KEY NOT NULL, program TEXT NOT NULL, title TEXT NOT NULL,
            activity_id INTEGER UNIQUE, activity_day TEXT
        )""")
        db.execute("INSERT INTO calendar_slots (day, program, title) VALUES (?, ?, ?)",
                   (str(day), "retired-program", "Старая программа"))
    action = _action(browser, "/week/move", day)
    target = day + timedelta(days=7)

    assert browser.post("/week/move", data={**action, "target": target}).status_code == 303
    assert plan.week(tmp_path, day) == ()
    assert plan.scheduled_workouts(tmp_path, target, target) == {target: ("Старая программа", False)}
