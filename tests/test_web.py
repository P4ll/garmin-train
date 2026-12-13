import re
from copy import deepcopy
from datetime import date, timedelta
from json import dumps, loads

import pytest
from web_helpers import field, submit

from garmin_train.application import plan
from garmin_train.domain.plan import Slot, week_start
from garmin_train.repositories import chatgpt, files
from garmin_train.repositories.calendar import Calendar
from garmin_train.repositories.constants import storage
from garmin_train.repositories.garmin import GarminRepository


def test_browser_can_move_a_suggested_workout_without_an_activity_id(client, tmp_path):
    monday = week_start(date.today()) + timedelta(days=7)
    tuesday = monday + timedelta(days=1)
    thursday = monday + timedelta(days=3)
    preview = client.get("/", query_string={"week": monday})
    assert "Предложение на неделю" in preview.text
    assert "Спина" in preview.text

    saved = submit(client, "/week", week=monday, **{str(tuesday): "back", str(thursday): "chest-arm"})

    assert saved.status_code == 200
    assert "Расписание сохранено." in saved.text
    assert Calendar(tmp_path).week(monday) == (Slot(tuesday, "back"), Slot(thursday, "chest-arm"))
    selected = client.get("/", query_string={"week": monday, "day": thursday})
    assert 'id="workout-title">Грудь и руки<' in selected.text
    assert "Жим лёжа" in selected.text


@pytest.mark.parametrize("confirmed", [False, True])
def test_previous_friday_shows_recorded_workout_separately_from_plan(client, tmp_path, confirmed):
    monday = week_start(date.today()) - timedelta(days=7)
    friday = monday + timedelta(days=4)
    files.save_workout(tmp_path, 4, {"date": str(friday), "activity_id": 4, "program": "Ноги и пресс", "sets": []})
    if confirmed:
        plan.save_week(Calendar(tmp_path), monday, {friday: "chest-arm"})

    page = client.get("/", query_string={"week": friday})

    assert page.status_code == 200
    assert '<span class="entry-source">Факт</span> Ноги и пресс' in page.text
    assert ('value="chest-arm" selected' in page.text) is confirmed
    assert ('Не привязано' in page.text) is confirmed
    assert "Предложение на неделю" not in page.text


def test_browser_links_a_workout_by_date_and_name_without_moving_other_days(client, tmp_path):
    monday = week_start(date.today()) - timedelta(days=7)
    thursday = monday + timedelta(days=3)
    friday = monday + timedelta(days=4)
    plan.save_week(Calendar(tmp_path), monday, {monday: "back", friday: "chest-arm"})
    title = "Тяги <после работы>"
    files.save_workout(tmp_path, 421337, {"date": str(thursday), "activity_id": 421337, "program": title,
                                         "sets": [[1, "T-bar row", 10, 40, None]]})
    page = client.get("/", query_string={"week": monday})
    assert "Тяги &lt;после работы&gt;" in page.text
    assert "Отметить выполненной" in page.text

    linked = submit(client, "/link", day=monday, activity=421337)

    assert "Тренировка отмечена выполненной." in linked.text
    assert Calendar(tmp_path).week(monday) == (Slot(monday, "back", 421337), Slot(friday, "chest-arm"))
    assert '<span class="entry-source">Факт</span> Тяги &lt;после работы&gt;' in linked.text
    assert '<option value="421337"' not in linked.text


def test_browser_applies_a_saved_weight_step_to_comparable_sets(client, tmp_path):
    program = tmp_path / "push.txt"
    program.write_text("# Грудь\nЖим — 3 [garmin=BENCH_PRESS/BARBELL_BENCH_PRESS]\n", encoding="utf-8")
    (tmp_path / "plan.toml").write_text('programs = ["push.txt"]\n', encoding="utf-8")
    today = date.today()
    monday = week_start(today) + timedelta(days=7)
    plan.save_week(Calendar(tmp_path), monday, {monday: str(program)})
    for age in (1, 2):
        files.save_workout(tmp_path, age, {"date": str(today - timedelta(days=age)), "activity_id": age, "program": "Грудь",
                                           "sets": [[n, "Жим", 12, 60, None] for n in (1, 2, 3)]})

    saved = submit(client, "/steps", day=monday, program=str(program), **{"1": "2,5"})

    assert saved.status_code == 200
    assert 'class="weight">62,5<' in saved.text
    assert 'value="2,5"' in saved.text


def test_sync_imports_workouts_and_renders_reauthentication(client, tmp_path, monkeypatch):
    today = date.today()
    monday = week_start(today)
    plan.save_week(Calendar(tmp_path), monday, {today: "back"})
    monkeypatch.setattr(GarminRepository, "resume", lambda _root: None)
    absent = submit(client, "/sync", week=monday)
    assert "Войди в Garmin" in absent.text
    assert not list(files.workout_logs(tmp_path))

    class ReadOnlyGarmin:
        errors = ()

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
    synced = submit(client, "/sync", week=monday)

    assert synced.status_code == 200
    assert "Тренировок сверено с Garmin: 1." in synced.text
    assert "Есть совпадение" in synced.text
    assert files.read_workout(tmp_path, 71)["sets"][0][2:4] == [10, 40]
    assert Calendar(tmp_path).week(monday)[0].activity_id is None


def test_browser_rejects_other_hosts_and_unverified_form_posts(client, tmp_path):
    monday = week_start(date.today())
    assert client.get("/", base_url="http://untrusted.test").status_code == 400
    response = client.post("/week", data={"week": monday, str(monday): "back"})
    assert response.status_code == 403
    assert Calendar(tmp_path).week(monday) == ()
    assert "frame-ancestors 'none'" in client.get("/").headers["Content-Security-Policy"]


@pytest.mark.parametrize(("query", "codes", "aliases"), [
    ("жим сидя на хаммере", ("BENCH_PRESS", "SHOULDER_PRESS"), ("от груди", "над головой")),
    ("несуществующее упражнение", (), ()),
    ("хамере жим сидя", ("BENCH_PRESS", "SHOULDER_PRESS"), ("от груди", "над головой")),
    ("жим ле", ("BENCH_PRESS",), ()),
    ("BENCH_PRESS/BARBELL_BENCH_PRESS", ("BENCH_PRESS/BARBELL_BENCH_PRESS",), ()),
    (" /_ ", (), ()),
])
def test_editor_search_ranks_names_and_garmin_codes(client, query, codes, aliases):
    matches = client.get("/exercises/search", query_string={"q": query}).json["matches"]
    if not codes:
        assert matches == []
        return
    top = matches[:len(codes)]
    assert {match["code"] for match in top} == set(codes)
    for alias in aliases:
        assert any(alias in match["aliases"] for match in top)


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
    files.save_workout(tmp_path, 71, {"date": str(day), "activity_id": 71, "program": "Ноги и пресс",
                                     "sets": [[1, "Старое", 8, 20, 15], [2, "", 10, 25, 20]]})
    monkeypatch.setattr(GarminRepository, "resume", lambda _root: repository)
    return day, path, repository


def editor_form(page):
    assert page.status_code == 200
    return {name: field(page, name) for name in ("csrf", "version")}


def test_browser_edits_an_imported_workout_and_keeps_rest_and_notes(client, tmp_path, recorded_session):
    day, path, repository = recorded_session
    calendar = client.get("/", query_string={"week": day})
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
    saved = files.read_workout(tmp_path, 71)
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
    first["repetitionCount"] = 20
    assert submit(client, "/restore", backup=backup.name, confirm="71").status_code == 400
    assert repository.state["sets"]["exerciseSets"][0]["repetitionCount"] == 20
    assert files.read_workout(tmp_path, 71)["sets"][0][2] == 15
    first["repetitionCount"] = 15
    assert submit(client, "/restore", backup=backup.name, confirm="71").status_code == 200
    assert repository.state == original
    assert files.read_workout(tmp_path, 71)["sets"][0][2] == 8


@pytest.mark.parametrize("source", ["garmin", "journal"])
def test_browser_refuses_to_overwrite_a_stale_workout(client, tmp_path, recorded_session, source):
    _, path, repository = recorded_session
    fields = editor_form(client.get(path))
    if source == "garmin":
        repository.state["sets"]["exerciseSets"][0]["repetitionCount"] = 9
    else:
        log = files.read_workout(tmp_path, 71)
        files.save_workout(tmp_path, 71, log | {"revision": "revised"})

    result = client.post(path, data=fields | {"reps-1": "11"})

    assert result.status_code == 409
    assert "Тренировка изменилась" in result.text
    assert not repository.writes
    assert not list((tmp_path / "backups").glob("*.json"))


def test_browser_keeps_invalid_draft_and_reports_partial_garmin_write(client, tmp_path, recorded_session):
    _, path, repository = recorded_session
    fields = editor_form(client.get(path))
    patch = {"exercise-1": "SQUAT/GOBLET_SQUAT", "weight-1": "22,5"}
    invalid = client.post(path, data=fields | patch | {"reps-1": "-2"})
    assert invalid.status_code == 400
    assert field(invalid, "reps-1") == "-2"
    assert field(invalid, "weight-1") == "22,5"
    assert not repository.writes

    original_note = repository.state["description"]
    repository.reject_note = True
    partial = client.post(path, data=fields | patch)
    assert partial.status_code == 502
    assert "подходы:" in partial.text
    assert "запись подтверждена" in partial.text and "без изменений" in partial.text
    assert "Команда отката:" in partial.text
    assert repository.state["sets"]["exerciseSets"][0]["weight"] == 22500
    assert repository.state["description"] == original_note
    assert files.read_workout(tmp_path, 71)["sets"][0][2:4] == [8, 20]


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
    saved = files.read_workout(tmp_path, 71)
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


def test_browser_will_not_apply_a_changed_template_or_load_an_arbitrary_path(client, recorded_session, saved_templates):
    _, path, repository = recorded_session
    template = saved_templates / "legs.txt"
    template.write_text("# Ноги\nПрисед с гирей — 2 [garmin=SQUAT/GOBLET_SQUAT]\n", encoding="utf-8")
    url = f"{path}?program=legs.txt"
    fields = editor_form(client.get(url))
    template.write_text("# Ноги\nГлубокий присед с гирей — 2 [garmin=SQUAT/GOBLET_SQUAT]\n", encoding="utf-8")

    result = client.post(url, data=fields)

    assert result.status_code == 409
    assert not repository.writes
    assert client.get(path, query_string={"program": "../legs.txt"}).status_code == 400


def test_trainer_chat_can_read_journal_by_date_by_default(
    client, tmp_path, recorded_session, monkeypatch,
):
    day, _, repository = recorded_session
    upcoming = date.today() + timedelta(days=7)
    monday = week_start(upcoming)
    plan.save_week(Calendar(tmp_path), monday, {upcoming: "chest-arm"})
    older = day - timedelta(days=40)
    for ident in (99, 100):
        files.save_workout(tmp_path, ident, {"date": str(older), "activity_id": ident, "program": f"Архив {ident}",
                                            "notes": "Личная заметка", "sets": [[1, "Жим", ident - 90, 60, None]]})
    calls = []

    def respond(_root, messages, *, context, journal_read):
        calls.append((messages, context, journal_read))
        return "<script>Test response</script>"

    monkeypatch.setattr(chatgpt, "coach_reply", respond)
    route = "/coach/chat"
    assert "Чат с тренером" in client.get("/").text
    assert client.get(route).status_code == 200
    assert client.post(route, data={"message": "Без CSRF"}).status_code == 403
    assert not calls

    page = submit(client, route, message="Что делать дальше?")
    assert page.status_code == 200
    assert "&lt;script&gt;Test response&lt;/script&gt;" in page.text
    messages, context, journal_read = calls.pop()
    assert messages == (("user", "Что делать дальше?"),)
    data = loads(context)
    assert data["next_workout"]["program"] == "Грудь и руки"
    assert any(row["name"] == "Жим лёжа" for row in data["next_workout"]["exercises"])
    assert "workouts" not in data
    latest = {"date_from": None, "date_to": None, "limit": 1, "offset": 0}
    result = journal_read(dumps(latest))
    assert result["workouts"][0]["sets"][0] == {"exercise": "Старое", "reps": 8, "kg": 20}
    archive = latest | {"date_from": str(older), "date_to": str(older)}
    assert journal_read(dumps(archive)) == {
        "workouts": [{"date": str(older), "program": "Архив 100",
                      "sets": [{"exercise": "Жим", "reps": 10, "kg": 60}]}],
        "next_offset": 1,
    }
    second_page = journal_read(dumps(archive | {"offset": 1}))
    assert second_page["workouts"][0]["program"] == "Архив 99"
    assert second_page["next_offset"] is None
    assert journal_read(dumps(archive | {"offset": 2})) == {"workouts": [], "next_offset": None}

    assert submit(client, route, message="Сколько повторов?").status_code == 200
    followup, followup_context, followup_read = calls.pop()
    assert followup == (*messages, ("assistant", "<script>Test response</script>"), ("user", "Сколько повторов?"))
    assert loads(followup_context) == data
    assert followup_read(dumps(latest)) == result
    assert "Что делать дальше?" in client.get(route).text
    cleared = submit(client, route, action="clear")
    assert "Что делать дальше?" not in cleared.text
    assert not calls and not repository.writes
    assert Calendar(tmp_path).week(monday) == (Slot(upcoming, "chest-arm"),)


def test_trainer_cannot_read_journal_with_invalid_arguments(client, monkeypatch):
    latest = {"date_from": None, "date_to": None, "limit": 1, "offset": 0}
    invalid = [
        "{", "null",
        dumps(latest | {"limit": 7}),
        dumps(latest | {"offset": True}),
        dumps(latest | {"date_from": "tomorrow", "date_to": "tomorrow"}),
        dumps(latest | {"date_from": "2026-11-02", "date_to": "2026-11-01"}),
    ]

    def respond(_root, messages, *, context, journal_read):
        for arguments in invalid:
            result = journal_read(arguments)
            assert "error" in result and "workouts" not in result, arguments
        return "Некорректный запрос журнала"

    monkeypatch.setattr(chatgpt, "coach_reply", respond)
    page = submit(client, "/coach/chat", message="Что было в журнале?")
    assert "Некорректный запрос журнала" in page.text


@pytest.mark.parametrize("message", [" ", "A" * 2001], ids=["blank", "too-long"])
def test_trainer_rejects_invalid_messages_before_sending(client, monkeypatch, message):
    def unexpected_request(*args, **kwargs):
        pytest.fail("Invalid question sent to ChatGPT")

    monkeypatch.setattr(chatgpt, "coach_reply", unexpected_request)
    response = submit(client, "/coach/chat", message=message)
    assert response.status_code == 400
    assert "Введи вопрос" in response.text


def test_trainer_chat_keeps_unsent_draft_on_failure(client, monkeypatch):
    def fail(*args, **kwargs):
        raise ValueError("Повтори coach-login.")

    monkeypatch.setattr(chatgpt, "coach_reply", fail)
    route = "/coach/chat"
    failure = submit(client, route, message="Можно ли перенести тренировку?")
    assert failure.status_code == 502
    assert "Повтори coach-login." in failure.text
    assert re.search(r'<textarea[^>]*>Можно ли перенести тренировку[?]</textarea>', failure.text)
    assert "Можно ли перенести тренировку?" not in client.get(route).text
