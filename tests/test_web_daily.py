import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from garminconnect import GarminConnectAuthenticationError
from web_helpers import field, submit

from garmin_train.bootstrap import build_workspace
from garmin_train.handlers.web.dependencies import get_workspace
from garmin_train.models.calendar import week_start
from garmin_train.repository.constants.garmin import TOKEN_FILE
from garmin_train.repository.garmin.garmin import GarminRepository
from garmin_train.repository.sqlite.journal import Journal
from garmin_train.services.planning import calendar as planning


def test_home_limits_recent_workouts_but_counts_the_entire_week(client, tmp_path):
    today = date.today()
    for ident in range(1, 8):
        day = today if ident < 7 else today - timedelta(days=7)
        Journal(tmp_path).save(ident, {
            "date": str(day), "activity_id": ident, "program": "<Жим>",
            "sets": [[1, "", 10, 40, 10], [2, "Тяга", None, None, None]],
        })

    home = client.get("/").text
    assert "2400 кг" in home
    assert re.findall(r'href="/workouts/(\d+)"', home) == ["6", "5", "4", "3", "2"]
    assert home.count("&lt;Жим&gt;") == 5
    assert "Проверить: 2" in home  # Missing exercise and missing reps in separate sets.


def test_home_switches_to_review_and_compares_daily_maxima(client, tmp_path, calendar, no_garmin, library):
    today = date.today()
    planning.save_week(calendar, library, week_start(today), {today: "back"})
    assert "Начать тренировку" in client.get("/").text
    for number, age, kg in [(1, 90, 100), (2, 6, 40), (3, 0, 45), (4, 0, 42)]:
        Journal(tmp_path).save(number, {
            "date": str(today - timedelta(days=age)), "activity_id": number,
            "program": "Силовая", "sets": [[1, "Тяга для теста", 8, kg, None]],
        })
    page = client.get("/").text
    assert "Записано сегодня" in page and "Начать тренировку" not in page
    assert "Разбор тренировки" in page and f'href="/gym?day={today}"' in page
    assert "Тяга для теста: от 40 до 45 кг" in page and "+5 кг" in page
    assert calendar.week(week_start(today))[0].activity_id is None


def test_backup_download_restores_journal_without_garmin_token(client, tmp_path):
    workout = {"date": "2026-11-02", "activity_id": 71, "program": "Жим", "sets": [[1, "Жим", 10, 40, 10]]}
    Journal(tmp_path).save(71, workout)
    token = tmp_path / TOKEN_FILE
    token.parent.mkdir()
    token.write_bytes(b"private-garmin-token")
    assert client.post("/settings/backup").status_code == 403

    restored = tmp_path / "restored"
    restored.mkdir()
    database = restored / "training.sqlite3"
    response = submit(client, "/settings/backup")
    assert "attachment;" in response.headers["Content-Disposition"]
    assert b"private-garmin-token" not in response.content
    database.write_bytes(response.content)
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("pragma integrity_check").fetchone() == ("ok",)
    assert Journal(restored).read(71) == workout


def test_display_settings_apply_to_other_pages(client, tmp_path):
    Journal(tmp_path).save(71, {
        "date": str(date.today()), "activity_id": 71, "program": "Жим", "sets": [[1, "Жим", 10, 40, 10]],
    })
    response = submit(client, "/settings", theme="dark", pounds="on")
    assert 'data-theme="dark"' in response.text
    home = client.get("/").text
    assert 'data-theme="dark"' in home
    assert "881,85 фунт." in home
    assert "400 кг" not in home


def test_workspace_override_isolates_settings_and_journal(client, tmp_path):
    other = build_workspace(tmp_path / "other")
    other.journal.save(71, {"date": "2026-12-01", "activity_id": 71, "program": "Спина", "sets": []})
    client.app.dependency_overrides[get_workspace] = lambda: other

    assert 'data-theme="dark"' in submit(client, "/settings", theme="dark").text
    assert client.get("/workouts/71").status_code == 200

    del client.app.dependency_overrides[get_workspace]
    assert 'data-theme="auto"' in client.get("/").text
    assert client.get("/workouts/71").status_code == 404


def test_unknown_program_path_cannot_replace_saved_schedule(client, calendar, library):
    response = submit(client, "/settings/schedule", weekday=["wed", "sat"], program=["back", "legs"])
    assert response.status_code == 200
    saved = planning.calendar_defaults(calendar, library)
    assert saved == ([2, 5], {"back": "Спина", "legs": "Ноги"})

    rejected = submit(client, "/settings/schedule", weekday="sun", program="/etc/private.toml")
    assert rejected.status_code == 400
    assert planning.calendar_defaults(calendar, library) == saved


@pytest.fixture
def garmin(monkeypatch):
    api = Mock()
    monkeypatch.setattr(GarminRepository, "resume", lambda root: GarminRepository(api))
    return api


def _rename_preview(client, tmp_path, garmin, current):
    url = "/workouts/71/rename"
    Journal(tmp_path).save(71, {"date": "2026-12-02", "activity_id": 71, "program": "Зал", "sets": []})
    garmin.get_activity.return_value = {
        "activityTypeDTO": {"typeKey": "strength_training"}, "activityName": current,
    }
    preview = submit(client, url, original="Зал", name="Ноги", target="garmin")
    assert preview.status_code == 200
    assert current in preview.text and "Ноги" in preview.text
    garmin.set_activity_name.assert_not_called()
    return url, {key: field(preview, key) for key in ("csrf", "name", "original", "version", "target")}


def test_garmin_rename_previews_checks_and_verifies_the_same_activity(client, tmp_path, garmin):
    url, data = _rename_preview(client, tmp_path, garmin, "Силовая")
    assert client.post(url, data=data | {"name": "Другое"}).status_code == 409
    garmin.get_activity.return_value["activityName"] = "Изменено на часах"
    assert client.post(url, data=data).status_code == 409
    garmin.set_activity_name.assert_not_called()
    assert Journal(tmp_path).read(71)["program"] == "Зал"

    def rename(ident, name):
        garmin.get_activity.return_value["activityName"] = name

    garmin.get_activity.return_value["activityName"] = "Силовая"
    garmin.set_activity_name.side_effect = rename
    response = client.post(url, data=data, follow_redirects=True)
    garmin.set_activity_name.assert_called_once_with("71", "Ноги")
    assert response.status_code == 200 and response.url.path == "/workouts/71"
    assert re.search(r"<h1\b[^>]*>\s*Ноги\s*</h1>", response.text)
    assert Journal(tmp_path).read(71)["program"] == "Ноги"
    assert client.post(url, data=data).status_code == 409
    garmin.set_activity_name.assert_called_once()


@pytest.mark.parametrize("failure", [None, GarminConnectAuthenticationError("private")], ids=["ignored", "auth"])
def test_unconfirmed_remote_rename_preserves_journal(client, tmp_path, garmin, failure):
    url, data = _rename_preview(client, tmp_path, garmin, "Зал")
    garmin.set_activity_name.side_effect = failure

    response = client.post(url, data=data)

    garmin.set_activity_name.assert_called_once_with("71", "Ноги")
    assert response.status_code == 502
    assert "Запись не подтверждена" in response.text
    assert "private" not in response.text
    assert Journal(tmp_path).read(71)["program"] == "Зал"


def test_automatic_import_requests_two_weeks_and_throttles_repeated_visits(client, tmp_path, garmin):
    today = date.today()
    start = today - timedelta(days=13)
    token = tmp_path / TOKEN_FILE
    token.parent.mkdir()
    token.touch()
    garmin.search_activities.return_value = []

    csrf = field(client.get("/"), "csrf")
    response = client.post("/sync", files={"csrf": (None, csrf), "auto": (None, "1")})
    assert response.json() == {"refresh": True}
    assert f"{start:%d.%m.%Y} — {today:%d.%m.%Y}" in client.get("/").text
    assert submit(client, "/sync", auto="1").status_code == 204
    garmin.search_activities.assert_called_once()
    query = garmin.search_activities.call_args.kwargs
    assert (query["startDate"], query["endDate"], query["start"]) == (str(start), str(today + timedelta(days=1)), 0)


def test_manual_import_preserves_last_successful_period_on_failure(client, garmin):
    day = date(2024, 2, 29)
    garmin.search_activities.return_value = []
    assert submit(client, "/sync", start=day, end="2024-02-28").status_code == 400
    garmin.search_activities.assert_not_called()

    synced = submit(client, "/sync", start=day, end=day)
    assert "29.02.2024 — 29.02.2024" in synced.text
    query = garmin.search_activities.call_args.kwargs
    assert (query["startDate"], query["endDate"], query["start"]) == ("2024-02-29", "2024-03-01", 0)

    garmin.search_activities.side_effect = GarminConnectAuthenticationError("private")
    failed = submit(client, "/sync", start="2024-03-01", end="2024-03-02")
    assert failed.status_code == 401
    assert "Синхронизация неполная" in failed.text
    assert "private" not in failed.text
    assert "29.02.2024 — 29.02.2024" in client.get("/settings").text


@pytest.fixture
def login_api(monkeypatch):
    api = Mock()
    api.client.di_token = "new-token"
    api.client.dump.side_effect = lambda path: Path(path).write_text(api.client.di_token)
    monkeypatch.setattr("garmin_train.repository.garmin.garmin.Garmin", lambda: api)
    return api


def test_failed_garmin_login_keeps_existing_token_and_hides_secrets(client, tmp_path, login_api):
    token = tmp_path / TOKEN_FILE
    token.parent.mkdir()
    token.write_text("previous-token")
    login_api.client.login.side_effect = GarminConnectAuthenticationError("private-response")

    response = submit(client, "/settings/garmin", email="me@example.org", password="private-password")

    assert response.status_code == 401
    assert "private" not in response.text
    assert token.read_text() == "previous-token"


def test_mfa_challenge_is_single_use_and_bound_to_one_browser(client, tmp_path, login_api):
    token = tmp_path / TOKEN_FILE
    login_api.client.login.return_value = ("needs_mfa", {"challenge": "private-state"})
    page = submit(client, "/settings/garmin", email="local@example.org", password="private-password")
    assert "Код подтверждения" in page.text
    assert "private" not in page.text

    other = TestClient(client.app, base_url=client.base_url)
    assert submit(other, "/settings/garmin", code="1234").status_code == 400
    login_api.resume_login.assert_not_called()
    assert not token.exists()
    assert "Вход в Garmin выполнен" in submit(client, "/settings/garmin", code="1234").text
    assert token.read_text() == "new-token"
    assert submit(client, "/settings/garmin", code="1234").status_code == 400
    login_api.resume_login.assert_called_once_with({"challenge": "private-state"}, "1234")


@pytest.mark.parametrize(("upload", "message", "pushed"), [
    pytest.param({}, "Загрузка не подтверждена", [], id="missing-workout-id"),
    pytest.param({"workoutId": 2**63}, "Загрузка не подтверждена", [], id="out-of-range-workout-id"),
    pytest.param({"workoutId": 42}, "Программа 42 создана", [42], id="device-rejected"),
])
def test_gym_never_pushes_an_unconfirmed_workout(client, calendar, garmin, upload, message, pushed, library):
    today = date.today()
    planning.save_week(calendar, library, week_start(today), {today: "back"})
    garmin.upload_workout.return_value = upload
    garmin.push_workout_to_device.side_effect = GarminConnectAuthenticationError("private")
    version = field(client.get("/gym"), "version")

    response = submit(client, "/gym", version=version, confirm="yes")

    assert response.status_code == 502
    assert message in response.text
    assert "private" not in response.text
    assert submit(client, "/gym", version=version, confirm="yes").status_code == 409
    garmin.upload_workout.assert_called_once()
    assert [call.args[0] for call in garmin.push_workout_to_device.call_args_list] == pushed


def test_gym_export_escapes_titles_and_sends_only_confirmed_snapshot(client, tmp_path, calendar, garmin, library):
    today = date.today()
    path = tmp_path / "plan-a.toml"
    path.write_text('name="</script><script>alert(1)</script>"\n[[exercises]]\nname="Жим"\n'
                    'garmin="BENCH_PRESS/BARBELL_BENCH_PRESS"\nsets=2\nreps=[12,10]\n'
                    'weight_kg=[40,42.5]\nrest_seconds=60\n', encoding="utf-8")
    planning.save_week(calendar, library, week_start(today), {today: str(path)})
    garmin.upload_workout.return_value = {"workoutId": 96}
    page = client.get("/gym")
    version = field(page, "version")
    offline = client.get("/gym?offline=1")
    assert "attachment" in offline.headers["Content-Disposition"]
    for view in (page, offline):
        assert "&lt;/script&gt;&lt;script&gt;alert(1)&lt;/script&gt;" in view.text
        assert "<script>alert(1)" not in view.text
    assert "csrf" not in offline.text
    assert "42,5" in offline.text
    assert "42,5" in client.get("/calendar").text
    assert "Цели заданы в программе." in page.text

    assert submit(client, "/gym", version=version).status_code == 400
    assert submit(client, "/gym", version="old", confirm="yes").status_code == 400
    garmin.upload_workout.assert_not_called()
    response = submit(client, "/gym", version=version, confirm="yes")
    assert "Garmin принял запрос" in response.text
    steps = garmin.upload_workout.call_args.args[0]["workoutSegments"][0]["workoutSteps"]
    assert [s["endConditionValue"] for s in steps] == [12, 60, 10]
    assert steps[2]["weightValue"] == 42500
    assert submit(client, "/gym", version=version, confirm="yes").status_code == 409
    garmin.upload_workout.assert_called_once()
    garmin.push_workout_to_device.assert_called_once_with(96)
