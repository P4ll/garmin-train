import re
from datetime import date, timedelta

import pytest

from garmin_train import plan
from garmin_train.repositories import files
from garmin_train.web import GarminRepository, create_app


@pytest.fixture
def browser(tmp_path):
    app = create_app(tmp_path)
    app.config.update(TESTING=True, SERVER_NAME="127.0.0.1")
    with app.test_client() as client:
        yield client


def submit(browser, route, data):
    response = browser.get("/")
    csrf = re.search(r'name="csrf" value="([^"]+)"', response.text).group(1)
    return browser.post(route, data={"csrf": csrf, **data}, follow_redirects=True)


def test_browser_can_move_a_suggested_workout_without_an_activity_id(browser, tmp_path):
    monday = plan.week_start(date.today()) + timedelta(days=7)
    tuesday = monday + timedelta(days=1)
    thursday = monday + timedelta(days=3)
    preview = browser.get("/", query_string={"week": monday})
    assert "Предложение на неделю" in preview.text
    assert "Спина" in preview.text

    saved = submit(browser, "/week", {"week": monday, str(tuesday): "back", str(thursday): "chest-arm"})

    assert saved.status_code == 200
    assert "Расписание сохранено." in saved.text
    assert plan.week(tmp_path, monday) == (plan.Slot(tuesday, "back"), plan.Slot(thursday, "chest-arm"))
    selected = browser.get("/", query_string={"week": monday, "day": thursday})
    assert 'id="workout-title">Грудь и руки<' in selected.text
    assert "Жим лёжа" in selected.text


@pytest.mark.parametrize("confirmed", [False, True])
def test_previous_friday_shows_recorded_workout_separately_from_plan(browser, tmp_path, confirmed):
    monday = plan.week_start(date.today()) - timedelta(days=7)
    friday = monday + timedelta(days=4)
    files.save_workout(tmp_path, 4, {"date": str(friday), "activity_id": 4, "program": "Ноги и пресс", "sets": []})
    if confirmed:
        plan.save_week(tmp_path, monday, {friday: "chest-arm"})

    page = browser.get("/", query_string={"week": friday})

    assert page.status_code == 200
    assert '<span class="entry-source">Факт</span> Ноги и пресс' in page.text
    assert ('value="chest-arm" selected' in page.text) is confirmed
    assert ('Не привязано' in page.text) is confirmed
    assert "Предложение на неделю" not in page.text


def test_browser_links_a_workout_by_date_and_name_without_moving_other_days(browser, tmp_path):
    monday = plan.week_start(date.today()) - timedelta(days=7)
    thursday = monday + timedelta(days=3)
    friday = monday + timedelta(days=4)
    plan.save_week(tmp_path, monday, {monday: "back", friday: "chest-arm"})
    title = "Тяги <после работы>"
    files.save_workout(tmp_path, 421337, {"date": str(thursday), "activity_id": 421337, "program": title,
                                         "sets": [[1, "T-bar row", 10, 40, None]]})
    page = browser.get("/", query_string={"week": monday})
    assert "Тяги &lt;после работы&gt;" in page.text
    assert "Отметить выполненной" in page.text

    linked = submit(browser, "/link", {"day": monday, "activity": 421337})

    assert "Тренировка отмечена выполненной." in linked.text
    assert plan.week(tmp_path, monday) == (plan.Slot(monday, "back", 421337), plan.Slot(friday, "chest-arm"))
    assert '<span class="entry-source">Факт</span> Тяги &lt;после работы&gt;' in linked.text
    assert '<option value="421337"' not in linked.text


def test_browser_applies_a_saved_weight_step_to_comparable_sets(browser, tmp_path):
    program = tmp_path / "push.txt"
    program.write_text("# Грудь\nЖим — 3 [garmin=BENCH_PRESS/BARBELL_BENCH_PRESS]\n", encoding="utf-8")
    (tmp_path / "plan.toml").write_text('programs = ["push.txt"]\n', encoding="utf-8")
    today = date.today()
    monday = plan.week_start(today) + timedelta(days=7)
    plan.save_week(tmp_path, monday, {monday: str(program)})
    for age in (1, 2):
        files.save_workout(tmp_path, age, {"date": str(today - timedelta(days=age)), "activity_id": age, "program": "Грудь",
                                           "sets": [[n, "Жим", 12, 60, None] for n in (1, 2, 3)]})

    saved = submit(browser, "/steps", {"day": monday, "program": str(program), "1": "2,5"})

    assert saved.status_code == 200
    assert 'class="weight">62,5<' in saved.text
    assert 'value="2,5"' in saved.text


def test_sync_imports_workouts_and_renders_reauthentication(browser, tmp_path, monkeypatch):
    today = date.today()
    monday = plan.week_start(today)
    plan.save_week(tmp_path, monday, {today: "back"})
    monkeypatch.setattr(GarminRepository, "resume", lambda _root: None)
    absent = submit(browser, "/sync", {"week": monday})
    assert "Войди в Garmin" in absent.text
    assert not list(files.workout_logs(tmp_path))

    class ReadOnlyGarmin:
        def strength_activity_page(self, start, end, offset):
            assert start <= today <= end
            return [] if offset else [{"activityId": 71, "activityName": "Спина",
                                       "activityType": {"typeKey": "strength_training"},
                                       "startTimeLocal": f"{today}T12:00:00"}]

        def read_exercise_sets(self, activity_id):
            assert activity_id == 71
            return {"exerciseSets": [{"setType": "ACTIVE", "messageIndex": 0, "repetitionCount": 10, "weight": 40000}]}

        def read_activity_description(self, activity_id):
            assert activity_id == 71
            return ""

    monkeypatch.setattr(GarminRepository, "resume", lambda _root: ReadOnlyGarmin())
    synced = submit(browser, "/sync", {"week": monday})

    assert synced.status_code == 200
    assert "Тренировок сверено с Garmin: 1." in synced.text
    assert "Есть совпадение" in synced.text
    assert files.read_workout(tmp_path, 71)["sets"][0][2:4] == [10, 40]
    assert plan.week(tmp_path, monday)[0].activity_id is None


def test_browser_rejects_other_hosts_and_unverified_form_posts(browser, tmp_path):
    monday = plan.week_start(date.today())
    assert browser.get("/", base_url="http://untrusted.test").status_code == 400
    response = browser.post("/week", data={"week": monday, str(monday): "back"})
    assert response.status_code == 403
    assert plan.week(tmp_path, monday) == ()
    assert "frame-ancestors 'none'" in browser.get("/").headers["Content-Security-Policy"]
