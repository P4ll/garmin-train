import re
from copy import deepcopy
from datetime import date, timedelta

import pytest
from garmin_helpers import GarminReads, activity
from web_helpers import field, submit

from garmin_train.models.calendar import Slot, week_start
from garmin_train.repository.constants import storage
from garmin_train.repository.garmin.garmin import GarminRepository
from garmin_train.repository.sqlite.journal import Journal
from garmin_train.services.planning import calendar as planning


def _week_text(page):
    return " ".join(re.sub(r"<[^>]+>", " ", page.text).split())


def test_browser_can_move_a_suggested_workout_without_an_activity_id(client, calendar):
    monday = week_start(date.today()) + timedelta(days=7)
    tuesday = monday + timedelta(days=1)
    thursday = monday + timedelta(days=3)
    preview = client.get("/", params={"week": monday})
    assert "Предложение на неделю" in preview.text
    assert "Спина" in preview.text

    saved = submit(client, "/week", week=monday, week_version=field(preview, "week_version"),
                   **{str(tuesday): "back", str(thursday): "chest-arm"})

    assert saved.status_code == 200
    assert "Расписание сохранено." in saved.text
    assert calendar.week(monday) == (Slot(tuesday, "back"), Slot(thursday, "chest-arm"))
    selected = client.get("/", params={"week": monday, "day": thursday})
    assert re.search(r"<h2\b[^>]*>\s*Грудь и руки\s*</h2>", selected.text)
    assert f'href="/gym?day={thursday}"' in selected.text
    assert "Жим лёжа" in selected.text


@pytest.mark.parametrize("confirmed", [False, True])
def test_previous_friday_shows_recorded_workout_separately_from_plan(client, tmp_path, calendar, confirmed, library):
    monday = week_start(date.today()) - timedelta(days=7)
    friday = monday + timedelta(days=4)
    Journal(tmp_path).save(4, {"date": str(friday), "activity_id": 4, "program": "Ноги и пресс", "sets": []})
    if confirmed:
        planning.save_week(calendar, library, monday, {friday: "chest-arm"})

    page = client.get("/", params={"week": friday})

    assert page.status_code == 200
    text = _week_text(page)
    assert "Факт Ноги и пресс" in text
    assert ("План Грудь и руки" in text) is confirmed
    assert ("Не привязано" in text) is confirmed
    assert "Предложение на неделю" not in text


def test_browser_links_a_workout_by_date_and_name_without_moving_other_days(client, tmp_path, calendar, library):
    monday = week_start(date.today()) - timedelta(days=7)
    thursday = monday + timedelta(days=3)
    friday = monday + timedelta(days=4)
    planning.save_week(calendar, library, monday, {monday: "back", friday: "chest-arm"})
    title = "Тяги <после работы>"
    Journal(tmp_path).save(421337, {"date": str(thursday), "activity_id": 421337, "program": title,
                                         "sets": [[1, "T-bar row", 10, 40, None]]})
    page = client.get("/", params={"week": monday})
    option = r'<option\b[^>]*\bvalue="421337"'
    assert re.search(option, page.text)
    assert f"{thursday:%d.%m} · Тяги &lt;после работы&gt;" in _week_text(page)
    assert "Отметить выполненной" in page.text

    linked = submit(client, "/link", day=monday, activity=421337, link_version=field(page, "link_version"))

    assert "Тренировка отмечена выполненной." in linked.text
    assert calendar.week(monday) == (Slot(monday, "back", 421337), Slot(friday, "chest-arm"))
    assert "Факт Тяги &lt;после работы&gt;" in _week_text(linked)
    assert not re.search(option, linked.text)


def test_browser_applies_a_saved_weight_step_to_comparable_sets(client, tmp_path, calendar, library):
    program = tmp_path / "push.txt"
    program.write_text("# Грудь\nЖим — 3 [garmin=BENCH_PRESS/BARBELL_BENCH_PRESS]\n", encoding="utf-8")
    (tmp_path / "plan.toml").write_text('programs = ["push.txt"]\n', encoding="utf-8")
    today = date.today()
    monday = week_start(today) + timedelta(days=7)
    planning.save_week(calendar, library, monday, {monday: str(program)})
    for age in (1, 2):
        Journal(tmp_path).save(age, {"date": str(today - timedelta(days=age)), "activity_id": age, "program": "Грудь",
                                           "sets": [[n, "Жим", 12, 60, None] for n in (1, 2, 3)]})

    saved = submit(client, "/steps", day=monday, program=str(program), **{"1": "2,5"})

    assert saved.status_code == 200
    assert re.search(r"<td\b[^>]*>\s*62,5\s*</td>", saved.text)
    assert field(saved, "1") == "2,5"


def test_sync_imports_workouts_and_renders_reauthentication(client, tmp_path, calendar, monkeypatch, library):
    today = date.today()
    monday = week_start(today)
    planning.save_week(calendar, library, monday, {today: "back"})
    absent = submit(client, "/sync", week=monday)
    assert "Войди в Garmin" in absent.text
    assert not Journal(tmp_path).logs()

    page = [activity(71, f"{today}T12:00:00") | {"activityName": "Спина"}]
    api = GarminReads({
        71: {"exerciseSets": [{"setType": "ACTIVE", "messageIndex": 0, "repetitionCount": 10, "weight": 40000}]},
    }, pages={0: page, 1: []})
    monkeypatch.setattr(GarminRepository, "resume", lambda _: api.repository)
    synced = submit(client, "/sync", week=monday)

    assert synced.status_code == 200
    assert "Тренировок сверено с Garmin: 1." in synced.text
    assert api.searches[0]["startDate"] <= str(today) < api.searches[0]["endDate"]
    assert "Есть совпадение" in synced.text
    assert Journal(tmp_path).read(71)["sets"][0][2:4] == [10, 40]
    assert calendar.week(monday)[0].activity_id is None


def test_browser_rejects_other_hosts_and_unverified_form_posts(client, calendar):
    monday = week_start(date.today())
    assert client.get("http://untrusted.test/").status_code == 400
    response = client.post("/week", data={"week": monday, str(monday): "back"})
    assert response.status_code == 403
    assert calendar.week(monday) == ()
    assert "frame-ancestors 'none'" in client.get("/").headers["Content-Security-Policy"]


def test_oversized_form_cannot_change_preferences(client):
    response = submit(client, "/settings", theme="dark", padding="x" * 65536)
    assert response.status_code == 413
    assert 'data-theme="auto"' in client.get("/").text


@pytest.mark.parametrize(("query", "expected"), [
    ("жим сидя на хаммере", {"BENCH_PRESS": "от груди", "SHOULDER_PRESS": "над головой"}),
    ("несуществующее упражнение", {}),
    ("хамере жим сидя", {"BENCH_PRESS": "от груди", "SHOULDER_PRESS": "над головой"}),
    ("жим ле", {"BENCH_PRESS": None}),
    ("BENCH_PRESS/BARBELL_BENCH_PRESS", {"BENCH_PRESS/BARBELL_BENCH_PRESS": None}),
    (" /_ ", {}),
])
def test_editor_search_ranks_names_and_garmin_codes(client, query, expected):
    matches = client.get("/exercises/search", params={"q": query}).json()["matches"]
    if not expected:
        assert matches == []
        return
    top = {match["code"]: match["aliases"] for match in matches[:len(expected)]}
    assert top.keys() == expected.keys()
    for code, alias in expected.items():
        if alias:
            assert alias in top[code]


@pytest.fixture
def recorded_session(tmp_path, monkeypatch):
    day = date.today() - timedelta(days=3)
    path = "/workouts/71/edit"
    rows = [
        {"setType": "ACTIVE", "messageIndex": 0, "repetitionCount": 8, "weight": 20000, "duration": 15},
        {"setType": "REST", "messageIndex": 1, "duration": 60},
        {"setType": "ACTIVE", "messageIndex": 2, "repetitionCount": 10, "weight": 25000, "duration": 20},
    ]

    class GarminForEditor:
        errors = ()

        def __init__(self):
            self.state = {"sets": {"exerciseSets": rows},
                          "description": "Моя заметка\n\n[garmin-train]\nСтарое — sets 1\n[/garmin-train]"}
            self.reject_note = False
            self.writes = []

        def read_activity(self, activity_id):
            assert activity_id == 71
            return "Силовая", day, deepcopy(self.state)

        def save_sets(self, activity_id, sets):
            assert activity_id == 71
            assert list((tmp_path / "backups").glob("71-*.json"))
            self.writes.append("sets")
            self.state["sets"] = deepcopy(sets)

        def save_description(self, activity_id, description):
            assert activity_id == 71
            self.writes.append("description")
            if self.reject_note:
                raise OSError("Note not written")
            self.state["description"] = description

    repository = GarminForEditor()
    Journal(tmp_path).save(71, {"date": str(day), "activity_id": 71, "program": "Ноги и пресс",
                                     "sets": [[1, "Старое", 8, 20, 15], [2, "", 10, 25, 20]]})
    monkeypatch.setattr(GarminRepository, "resume", lambda _root: repository)
    return day, path, repository


def editor_form(page):
    assert page.status_code == 200
    return {name: field(page, name) for name in ("csrf", "version")}


def test_browser_edits_an_imported_workout_and_keeps_rest_and_notes(client, tmp_path, recorded_session):
    day, path, repository = recorded_session
    calendar = client.get("/", params={"week": day})
    assert f'href="{path}"' in calendar.text
    fields = editor_form(client.get(path))
    original = deepcopy(repository.state)
    assert not repository.writes

    updated = client.post(path, data=fields | {"exercise-1": "SQUAT/GOBLET_SQUAT", "reps-1": "11", "weight-1": "22,5",
                                              "weight-2": ""}, follow_redirects=True)

    assert updated.status_code == 200
    assert "Garmin подтвердил запись" in updated.text
    first, rest, second = repository.state["sets"]["exerciseSets"]
    assert (first["repetitionCount"], first["weight"], first["exercises"][0]["name"]) == (11, 22500, "GOBLET_SQUAT")
    assert rest == original["sets"]["exerciseSets"][1]
    assert (second["repetitionCount"], second["weight"], second["duration"]) == (10, -1, 20)
    assert repository.state["description"] == "Моя заметка"
    saved = Journal(tmp_path).read(71)
    assert saved["program"] == "Ноги и пресс" and saved["sets"][0][2:4] == [11, 22.5]


def test_restore_requires_exact_backup_and_refuses_modified_remote(client, tmp_path, recorded_session):
    _, path, repository = recorded_session
    original = deepcopy(repository.state)
    fields = editor_form(client.get(path))
    assert client.post(path, data=fields | {"reps-1": "15"}).status_code == 303
    backup, = (tmp_path / "backups").glob("*.json")
    assert backup.name in client.get("/restore").text
    assert submit(client, "/restore", backup="../" + backup.name, confirm="71").status_code == 400
    assert submit(client, "/restore", backup=backup.name, confirm="7").status_code == 400
    first = repository.state["sets"]["exerciseSets"][0]
    assert first["repetitionCount"] == 15
    assert Journal(tmp_path).read(71)["sets"][0][2] == 15
    first["repetitionCount"] = 20
    assert submit(client, "/restore", backup=backup.name, confirm="71").status_code == 409
    assert repository.state["sets"]["exerciseSets"][0]["repetitionCount"] == 20
    assert Journal(tmp_path).read(71)["sets"][0][2] == 15
    first["repetitionCount"] = 15
    assert submit(client, "/restore", backup=backup.name, confirm="71").status_code == 200
    assert repository.state == original
    assert Journal(tmp_path).read(71)["sets"][0][2] == 8


@pytest.mark.parametrize("source", ["garmin", "journal"])
def test_browser_refuses_to_overwrite_a_stale_workout(client, tmp_path, recorded_session, source):
    _, path, repository = recorded_session
    fields = editor_form(client.get(path))
    if source == "garmin":
        repository.state["sets"]["exerciseSets"][0]["repetitionCount"] = 9
    else:
        log = Journal(tmp_path).read(71)
        Journal(tmp_path).save(71, log | {"revision": "revised"})

    current = Journal(tmp_path).read(71)
    result = client.post(path, data=fields | {"reps-1": "11"})

    assert result.status_code == 409
    assert "Тренировка изменилась" in result.text
    assert Journal(tmp_path).read(71) == current
    assert not repository.writes
    assert not list((tmp_path / "backups").glob("*.json"))


def test_browser_keeps_invalid_draft_without_saving(client, tmp_path, recorded_session):
    _, path, repository = recorded_session
    original = Journal(tmp_path).read(71)
    draft = {"exercise-1": "SQUAT/GOBLET_SQUAT", "weight-1": "22,5", "reps-1": "-2"}

    invalid = client.post(path, data=editor_form(client.get(path)) | draft)

    assert invalid.status_code == 400
    assert "Подход 1" in invalid.text
    assert {key: field(invalid, key) for key in draft} == draft
    assert not repository.writes
    assert Journal(tmp_path).read(71) == original


def test_browser_reports_partial_garmin_write_without_updating_journal(client, tmp_path, recorded_session):
    _, path, repository = recorded_session
    fields = editor_form(client.get(path))
    patch = {"exercise-1": "SQUAT/GOBLET_SQUAT", "weight-1": "22,5"}
    original_note = repository.state["description"]
    repository.reject_note = True
    partial = client.post(path, data=fields | patch)
    assert partial.status_code == 502
    assert "подходы:" in partial.text
    assert "запись подтверждена" in partial.text and "без изменений" in partial.text
    backup, = (tmp_path / "backups").glob("71-*.json")
    assert "В настройках выбери резервную копию" in partial.text and backup.name in partial.text
    assert "uv run app.py restore" not in partial.text
    assert repository.state["sets"]["exerciseSets"][0]["weight"] == 22500
    assert repository.state["description"] == original_note
    assert Journal(tmp_path).read(71)["sets"][0][2:4] == [8, 20]


@pytest.fixture
def saved_templates(tmp_path, monkeypatch):
    root = tmp_path / "programs"
    root.mkdir()
    monkeypatch.setattr(storage, "PROGRAMS_DIR", root)
    return root


def test_program_preview_applies_toml_measurements_and_saves_the_whole_program(
    client, tmp_path, recorded_session, saved_templates,
):
    _, path, repository = recorded_session
    (saved_templates / "legs.toml").write_text("""
name = "Обновлённые ноги"

[[exercises]]
name = "Присед с гирей"
garmin = "SQUAT/GOBLET_SQUAT"
sets = 1
reps = [9]
weight_kg = [22.5]

[[exercises]]
name = "Моё упражнение"
garmin = "-"
sets = 1
""", encoding="utf-8")
    url = f"{path}?program=legs.toml"
    page = client.get(url)
    assert page.status_code == 200
    assert "Обновлённые ноги · предпросмотр" in page.text
    assert field(page, "reps-1") == "9"
    assert field(page, "weight-1") == "22.5"
    assert not repository.writes
    assert not list((tmp_path / "backups").glob("*.json"))

    result = client.post(url, data=editor_form(page) | {"reps-1": "11"})

    assert result.status_code == 303
    saved = Journal(tmp_path).read(71)
    assert saved["program"] == "Обновлённые ноги"
    assert [row[1] for row in saved["sets"]] == ["Присед с гирей", "Моё упражнение"]
    assert saved["sets"][0][2:4] == [11, 22.5]
    assert saved["note_only"] == [2]
    first, rest, second = repository.state["sets"]["exerciseSets"]
    assert first["exercises"][0]["name"] == "GOBLET_SQUAT"
    assert rest == {"setType": "REST", "messageIndex": 1, "duration": 60}
    assert "exercises" not in second
    assert "Моя заметка" in repository.state["description"]


def test_mismatched_txt_program_requires_explicit_assignments(client, recorded_session, saved_templates):
    _, path, repository = recorded_session
    (saved_templates / "legs.txt").write_text(
        "# Ноги\nПрисед с гирей — 4 [garmin=SQUAT/GOBLET_SQUAT]\n", encoding="utf-8",
    )
    url = f"{path}?program=legs.txt"
    preview = client.get(url)
    assert "Подходы не совпали однозначно" in preview.text
    fields = editor_form(preview)
    invalid = client.post(url, data=fields | {"exercise-1": "1.0", "exercise-2": "0"})
    assert invalid.status_code == 400
    assert "Подход 1" in invalid.text
    assert not repository.writes

    incomplete = client.post(url, data=fields | {"exercise-1": "0"})
    assert incomplete.status_code == 400
    assert "Подход 2" in incomplete.text
    assert not repository.writes

    result = client.post(url, data=fields | {"exercise-1": "1", "exercise-2": "0"})

    assert result.status_code == 303
    first, _, second = repository.state["sets"]["exerciseSets"]
    assert first["exercises"][0]["name"] == "GOBLET_SQUAT"
    assert (first["repetitionCount"], first["weight"]) == (8, 20000)
    assert "exercises" not in second


def test_browser_will_not_apply_a_changed_template(client, recorded_session, saved_templates):
    _, path, repository = recorded_session
    template = saved_templates / "legs.txt"
    template.write_text("# Ноги\nПрисед с гирей — 2 [garmin=SQUAT/GOBLET_SQUAT]\n", encoding="utf-8")
    url = f"{path}?program=legs.txt"
    fields = editor_form(client.get(url))
    template.write_text("# Ноги\nГлубокий присед с гирей — 2 [garmin=SQUAT/GOBLET_SQUAT]\n", encoding="utf-8")

    result = client.post(url, data=fields)

    assert result.status_code == 409
    assert not repository.writes


def test_browser_rejects_a_readable_template_outside_the_library(client, recorded_session, saved_templates):
    _, path, repository = recorded_session
    outside = saved_templates.parent / "legs.txt"
    outside.write_text("# Ноги\nПрисед с гирей — 2 [garmin=SQUAT/GOBLET_SQUAT]\n", encoding="utf-8")

    response = client.get(path, params={"program": "../legs.txt"})

    assert response.status_code == 400
    assert "Выбери программу из папки programs/" in response.text
    assert not repository.writes
