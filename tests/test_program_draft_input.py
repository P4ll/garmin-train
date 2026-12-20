import json

import pytest
from web_helpers import field

pytestmark = pytest.mark.usefixtures("no_garmin")

_ROW = {"name": "Жим", "code": "-", "rest": "", "sets": [["", ""]]}
_DRAFT_ERROR = "Не удалось прочитать черновик упражнений."


def _post_draft(client, raw, *, name="Моя программа"):
    page = client.get("/programs/new")
    return client.post("/programs/new", data={"csrf": field(page, "csrf"), "name": name, "exercises": raw})


@pytest.mark.parametrize("raw", [
    pytest.param("[", id="invalid-json"),
    pytest.param("{}", id="root-object"),
    pytest.param("[null]", id="null-row"),
    pytest.param(json.dumps([{key: value for key, value in _ROW.items() if key != "rest"}]), id="missing-rest"),
    pytest.param(json.dumps([_ROW] * 101), id="too-many-exercises"),
    pytest.param('[' * 1200 + '0' + ']' * 1200, id="deeply-nested-json"),
])
def test_invalid_draft_document_keeps_localized_error(client, library, raw):
    response = _post_draft(client, raw)

    assert response.status_code == 400
    assert _DRAFT_ERROR in response.text
    assert not library.personal()


@pytest.mark.parametrize("changes", [
    pytest.param({"name": 7}, id="coerced-name"),
    pytest.param({"code": None}, id="null-code"),
    pytest.param({"rest": False}, id="coerced-rest"),
    pytest.param({"name": "я" * 201}, id="long-exercise-name"),
    pytest.param({"code": "-" * 201}, id="long-code"),
    pytest.param({"rest": "0" * 17}, id="long-rest"),
    pytest.param({"sets": "12"}, id="non-array-sets"),
    pytest.param({"sets": []}, id="no-sets"),
    pytest.param({"sets": [["", ""]] * 101}, id="too-many-sets"),
    pytest.param({"sets": [{"0": "", "1": ""}]}, id="non-array-pair"),
    pytest.param({"sets": [[""]]}, id="short-pair"),
    pytest.param({"sets": [["", "", ""]]}, id="long-pair"),
    pytest.param({"sets": [[12, ""]]}, id="coerced-reps"),
    pytest.param({"sets": [["", ["20"]]]}, id="nested-weight"),
    pytest.param({"sets": [["0" * 41, ""]]}, id="long-reps"),
    pytest.param({"sets": [["", "0" * 41]]}, id="long-weight"),
    pytest.param({"name": "\ud800"}, id="lone-high-surrogate"),
    pytest.param({"sets": [["", "\udfff"]]}, id="lone-low-surrogate"),
])
def test_invalid_draft_row_is_not_redisplayed_or_saved(client, library, changes):
    response = _post_draft(client, json.dumps([_ROW | {"name": "Первый черновик"}, _ROW | changes]))

    assert response.status_code == 400
    assert _DRAFT_ERROR in response.text
    assert "Первый черновик" not in response.text
    assert not library.personal()


def test_draft_accepts_inclusive_limits_and_ignores_extra_fields(client, library):
    label = "🏋" * 200
    rows = [_ROW | {
        "name": label, "rest": "0" * 16, "sets": [["0" * 40, "0" * 40]] * 100, "extra": {"ignored": [1]},
    }, *([_ROW] * 99)]
    response = _post_draft(client, json.dumps(rows))

    assert response.status_code == 303
    path, = library.personal().values()
    _, exercises = library.load(str(path))
    assert len(exercises) == 100
    first = exercises[0]
    assert (first.name, first.rest_seconds, first.count) == (label, 0, 100)
    assert first.measurements == ({"repetitionCount": 0, "weight": 0},) * 100


def test_semantically_invalid_draft_keeps_fields_and_specific_error(client, library):
    row = _ROW | {"name": "Мой <черновик>", "sets": [["8", "20"], ["1.5", "40"]]}
    response = _post_draft(client, json.dumps([row]))

    assert response.status_code == 400
    assert "Упражнение 1, подход 2: Повторы должны быть целым числом." in response.text
    assert 'value="Мой &lt;черновик&gt;"' in response.text
    assert 'value="1.5"' in response.text
    assert not library.personal()


def test_empty_draft_uses_program_validation_error(client, library):
    response = _post_draft(client, "[]")

    assert response.status_code == 400
    assert "В программе нужны name и хотя бы один блок [[exercises]]." in response.text
    assert not library.personal()


@pytest.mark.parametrize("name", ["я" * 161, "Из зала\nМой план", " "])
def test_invalid_program_name_keeps_exercise_draft(client, library, name):
    response = _post_draft(client, json.dumps([_ROW]), name=name)

    assert response.status_code == 400
    assert "Укажи название программы (до 160 символов, одной строкой)." in response.text
    assert 'value="Жим"' in response.text
    assert not library.personal()
