import re
from types import SimpleNamespace

import pytest
from garmin_helpers import GarminReads
from web_helpers import field, make_client

from garmin_train.repositories import files
from garmin_train.repositories.journal import Journal

pytestmark = pytest.mark.usefixtures("no_garmin")


def _form(page, number=1, *, selected=None):
    assert page.status_code == 200
    url = f"{page.request.path}/effort/{number}"
    match = re.search(rf'<form\b[^>]*action="{url}"[^>]*>.*?</form>', page.text, re.DOTALL)
    assert match, f"Missing effort form for set {number} on {page.request.path}"
    form = SimpleNamespace(text=match[0], request=page.request, status_code=page.status_code)
    if selected is not None:
        assert f'value="{selected}" selected' in form.text
    return url, {name: field(form, name) for name in ("csrf", "set_version")}


def _recorded(index):
    return {
        "setType": "ACTIVE", "messageIndex": index, "startTime": f"2026-12-02T07:00:0{index}",
        "repetitionCount": 8, "weight": 22500, "duration": 28.5,
        "exercises": [{"category": "SQUAT", "name": "GOBLET_SQUAT", "probability": 100}],
    }


def test_effort_is_local_persists_across_resync_and_can_be_cleared(client, tmp_path):
    journal = Journal(tmp_path)
    recorded = [_recorded(1), _recorded(2)]
    source = GarminReads({71: {"exerciseSets": recorded}, 72: {"exerciseSets": [_recorded(1)]}})
    assert source.sync(tmp_path).with_sets == 2
    prior = journal.read(71)

    path = "/workouts/71"
    page = client.get(path)
    assert 'href="#workout-effort">Оценить подходы' in page.text
    url, form = _form(page)
    result = client.post(url, data=form | {"effort": "RPE:8.5"}, follow_redirects=True)
    assert result.status_code == 200
    assert "Сохранено: RIR 1,5 · RPE 8,5" in result.text
    assert journal.read(71) == prior
    assert journal.efforts(journal.logs()) == {(71, 1): 1.5}

    recorded.reverse()  # Identical rows trade position; effort follows the Garmin identity.
    assert source.sync(tmp_path).with_sets == 2
    assert journal.efforts(journal.logs()) == {(71, 2): 1.5}
    assert client.post(url, data=form | {"effort": "RIR:4"}).status_code == 409
    assert journal.efforts(journal.logs()) == {(71, 2): 1.5}

    client = make_client(tmp_path)
    restored = client.get(path)
    url, form = _form(restored, number=2, selected="RIR:1.5")
    assert client.post(url, data=form | {"effort": "RIR:0"}).status_code == 303
    assert journal.efforts(journal.logs()) == {(71, 2): 0.0}
    page = client.get(path)
    assert "Сохранено: RIR 0 · RPE 10" in page.text
    url, form = _form(page, number=2, selected="RIR:0")
    cleared = client.post(url, data=form | {"effort": ""}, follow_redirects=True)
    assert cleared.status_code == 200
    assert "Сохранено:" not in cleared.text
    assert journal.efforts(journal.logs()) == {}


@pytest.mark.parametrize("stable_key", [False, True], ids=["legacy", "stable-key"])
def test_effort_uses_row_number_and_does_not_follow_changed_measurements(client, tmp_path, stable_key):
    journal = Journal(tmp_path)
    log = {"activity_id": 71, "date": "2026-12-02", "sets": [[7, "<img src=x>", 8, 45, None]]}
    if stable_key:
        log["label_keys"] = [[7, "2026-12-02T07:00:00", "SQUAT", "GOBLET_SQUAT"]]
    journal.save(71, log)
    files.write_json(tmp_path / "preferences.json", {"pounds": True})
    page = client.get("/workouts/71")
    assert "№ 7 · &lt;img src=x&gt;" in page.text
    assert "Вес: 99,21 фунт." in page.text
    url, form = _form(page, number=7)
    assert client.post(url, data=form | {"effort": "RPE:6"}).status_code == 303
    assert journal.efforts(journal.logs()) == {(71, 7): 4.0}
    url, form = _form(client.get("/workouts/71"), number=7)

    journal.save(71, log | {"program": "Переименована"})
    assert journal.efforts(journal.logs()) == {(71, 7): 4.0}
    journal.save(71, log | {"sets": [[7, "<img src=x>", 9, 45, None]]})
    assert journal.efforts(journal.logs()) == {}
    stale = client.post(url, data=form | {"effort": "RIR:1"})
    assert stale.status_code == 409
    assert "Открой тренировку заново" in stale.text
    assert journal.efforts(journal.logs()) == {}


@pytest.fixture
def single_set_journal(tmp_path):
    journal = Journal(tmp_path)
    journal.save(71, {"activity_id": 71, "date": "2026-12-02", "sets": [[1, "Присед", 8, 45, None]]})
    return journal


@pytest.mark.parametrize("score", [None, "RPE:5.5", "RPE:10.5", "RIR:-0.5", "RIR:4.5", "RIR:1.25", "RIR:NaN", "8"])
def test_invalid_effort_does_not_overwrite_a_score(client, single_set_journal, score):
    journal = single_set_journal
    url, form = _form(client.get("/workouts/71"))
    assert client.post(url, data=form | {"effort": "RIR:2"}).status_code == 303
    url, form = _form(client.get("/workouts/71"), selected="RIR:2")
    if score is not None:
        form["effort"] = score
    response = client.post(url, data=form)
    assert response.status_code == 400
    assert "Выбери оценку из списка" in response.text
    assert journal.efforts(journal.logs()) == {(71, 1): 2.0}


@pytest.mark.parametrize("csrf", [{}, {"csrf": "wrong"}], ids=["missing", "wrong"])
def test_effort_requires_csrf(client, single_set_journal, csrf):
    journal = single_set_journal
    url, form = _form(client.get("/workouts/71"))
    data = {"set_version": form["set_version"], "effort": "RIR:2"}
    assert client.post(url, data=data | csrf).status_code == 403
    assert journal.efforts(journal.logs()) == {}


def test_outdated_form_cannot_clear_a_new_rating(client, single_set_journal):
    journal = single_set_journal
    url, form = _form(client.get("/workouts/71"))
    assert client.post(url, data=form | {"effort": "RIR:3.5"}).status_code == 303
    assert client.post(url, data=form | {"effort": ""}).status_code == 409
    assert journal.efforts(journal.logs()) == {(71, 1): 3.5}
