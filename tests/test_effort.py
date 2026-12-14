import re
from types import SimpleNamespace

import pytest
from garmin_helpers import GarminReads
from web_helpers import field, make_client

from garmin_train.repositories import files
from garmin_train.repositories.journal import Journal

pytestmark = pytest.mark.usefixtures("no_garmin")


def _form(page, activity=71, number=1):
    url = f"/workouts/{activity}/effort/{number}"
    match = re.search(rf'<form\b[^>]*action="{url}"[^>]*>.*?</form>', page.text, re.DOTALL)
    assert match, f"Missing effort form for set {number} on {page.request.path} (HTTP {page.status_code})"
    form = SimpleNamespace(text=match[0], request=page.request)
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

    client = make_client(tmp_path)
    restored = client.get(path)
    assert 'value="RIR:1.5" selected' in restored.text
    url, form = _form(restored, number=2)
    assert client.post(url, data=form | {"effort": "RIR:0"}).status_code == 303
    assert journal.efforts(journal.logs()) == {(71, 2): 0.0}
    page = client.get(path)
    assert "Сохранено: RIR 0 · RPE 10" in page.text
    url, form = _form(page, number=2)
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


@pytest.mark.parametrize("score", [None, "RPE:5.5", "RPE:10.5", "RIR:-0.5", "RIR:4.5", "RIR:1.25", "RIR:NaN", "8"])
def test_invalid_effort_does_not_overwrite_a_score(client, tmp_path, score):
    journal = Journal(tmp_path)
    journal.save(71, {"activity_id": 71, "date": "2026-12-02", "sets": [[1, "Присед", 8, 45, None]]})
    url, form = _form(client.get("/workouts/71"))
    assert client.post(url, data=form | {"effort": "RIR:2"}).status_code == 303
    url, form = _form(client.get("/workouts/71"))
    if score is not None:
        form["effort"] = score
    assert client.post(url, data=form).status_code == 400
    assert journal.efforts(journal.logs()) == {(71, 1): 2.0}


def test_effort_requires_csrf_and_rejects_an_outdated_rating_form(client, tmp_path):
    journal = Journal(tmp_path)
    journal.save(71, {"activity_id": 71, "date": "2026-12-02", "sets": [[1, "Присед", 8, 45, None]]})
    url, form = _form(client.get("/workouts/71"))
    missing_csrf = {"set_version": form["set_version"], "effort": "RIR:2"}
    assert client.post(url, data=missing_csrf).status_code == 403
    assert client.post(url, data=missing_csrf | {"csrf": "wrong"}).status_code == 403
    assert journal.efforts(journal.logs()) == {}
    assert client.post(url, data=form | {"effort": "RIR:3.5"}).status_code == 303
    assert client.post(url, data=form | {"effort": ""}).status_code == 409
    assert journal.efforts(journal.logs()) == {(71, 1): 3.5}
