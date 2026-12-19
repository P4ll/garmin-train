import json
import os
import re
import stat
from datetime import date, timedelta

import pytest
from web_helpers import field

from garmin_train.repositories import files
from garmin_train.repositories.programs import (
    convert_program,
    load_program,
    user_programs,
)

pytestmark = pytest.mark.usefixtures("no_garmin")

_BENCH = "BENCH_PRESS/BARBELL_BENCH_PRESS"


def _row(name="Жим", *, code=_BENCH, rest="", pairs=(("", ""),)):
    return {"name": name, "code": code, "rest": rest, "sets": pairs}


def _save(client, page, rows, *, name="Жим и тяга", target="/programs/new"):
    return client.post(target, data={
        "csrf": field(page, "csrf"), "version": field(page, "version"),
        "name": name, "exercises": json.dumps(rows, ensure_ascii=False),
    })


def test_create_and_edit_private_program_preserves_order_and_planned_values(client, tmp_path):
    page = client.get("/programs/new")
    assert page.status_code == 200
    assert client.post("/programs/new", data={"name": "Жим"}).status_code == 403
    assert client.get("/exercises/search", query_string={"q": _BENCH}).json["matches"][0]["code"] == _BENCH
    rows = [
        _row(rest="90", pairs=(("12", "17,125"), ("", "0"), ("-", "-"))),
        _row("Моя разминка", code="-", pairs=(("0", ""),)),
    ]
    saved = _save(client, page, rows)
    assert saved.status_code == 303 and saved.location == "/programs"
    (filename, path), = user_programs(tmp_path).items()
    assert path == tmp_path.resolve() / "programs" / filename and path.is_absolute()
    if os.name != "nt":
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    name, exercises = load_program(path, tmp_path)
    assert name == "Жим и тяга"
    assert [(ex.name, ex.count, ex.rest_seconds) for ex in exercises] == [("Жим", 3, 90), ("Моя разминка", 1, None)]
    assert exercises[0].measurements == (
        {"repetitionCount": 12, "weight": 17125}, {"weight": 0}, {"repetitionCount": None, "weight": -1},
    )
    assert exercises[1].measurements == ({"repetitionCount": 0},)

    edit_url = f"/programs/{filename}/edit"
    edit = client.get(edit_url)
    assert edit.status_code == 200 and 'data-rest value="90"' in edit.text
    assert 'data-weight value="17.125"' in edit.text and 'data-weight value="-"' in edit.text
    updated = _save(client, edit, rows[::-1], name="Новый порядок", target=edit_url)
    assert updated.status_code == 303
    updated_name, reordered = load_program(path, tmp_path)
    assert updated_name == "Новый порядок" and reordered == exercises[::-1]
    assert user_programs(tmp_path) == {filename: path}
    assert "Новый порядок" in client.get("/programs").text


@pytest.fixture
def saved_program(client, tmp_path):
    assert _save(client, client.get("/programs/new"), [_row()]).status_code == 303
    (filename, path), = user_programs(tmp_path).items()
    return f"/programs/{filename}/edit", path


def test_library_previews_personal_exercises_and_schedules_by_filename(client, tmp_path):
    saved = _save(client, client.get("/programs/new"), [_row("Жим <узкий>", pairs=(("8", "40"), ("6", "42")))])
    library = client.get(saved.location)
    assert "Жим &lt;узкий&gt;" in library.text
    filename = field(library, "program")
    day = date.today() + timedelta(days=7)

    preview = client.get("/calendar", query_string={"week": day, "program": filename})

    assert preview.status_code == 200
    assert 'id="workout-title">Жим и тяга<' in preview.text
    assert 'class="weight">40<br>42<' in preview.text
    assert filename in user_programs(tmp_path)


def test_stale_edit_keeps_newer_program_and_shows_draft(client, saved_program):
    edit_url, path = saved_program
    old = client.get(edit_url)
    assert _save(client, old, [_row("Свежая версия")], target=edit_url).status_code == 303
    current = path.read_bytes()
    stale = _save(client, old, [_row("Мой черновик")], target=edit_url)
    assert stale.status_code == 409
    assert "Мой черновик" in stale.text and "Открыть актуальную версию" in stale.text
    assert path.read_bytes() == current


def test_failed_sync_keeps_original_program_without_partial_files(client, saved_program, monkeypatch):
    edit_url, path = saved_program
    current = path.read_bytes()
    latest = client.get(edit_url)

    def fail_sync(_):
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", fail_sync)
    response = _save(client, latest, [_row("Новая версия")], target=edit_url)
    assert response.status_code == 503
    assert path.read_bytes() == current
    assert list(path.parent.iterdir()) == [path]


def test_duplicate_builtin_and_personal_without_conflicting_filenames(client, tmp_path):
    builtins = files.program_template_paths()
    source = builtins["back.txt"]
    before = source.read_bytes()
    assert client.get("/programs/back.txt/edit").status_code == 404
    duplicate = client.get("/programs/back.txt/duplicate")
    assert duplicate.status_code == 200
    assert "Спина — копия" in duplicate.text and "Тяга Т-грифа" in duplicate.text
    assert not user_programs(tmp_path)
    assert _save(client, duplicate, [_row()], name="back").status_code == 303
    first, = user_programs(tmp_path)
    assert first != "back.toml"
    copy = client.get(f"/programs/{first}/duplicate")
    assert "back — копия" in copy.text
    assert _save(client, copy, [_row(rest="0")], name="back").status_code == 303
    paths = user_programs(tmp_path)
    assert len(paths) == 2 and source.read_bytes() == before
    assert load_program(paths[first], tmp_path)[1][0].rest_seconds is None
    assert load_program(next(path for name, path in paths.items() if name != first), tmp_path)[1][0].rest_seconds == 0


def test_journal_import_uses_contiguous_runs_and_does_not_copy_active_duration_as_rest(client, tmp_path):
    files.save_workout(tmp_path, 91, {
        "activity_id": 91, "date": "2026-11-03", "program": "Из зала",
        "sets": [[1, _BENCH, 8, 32.5, 19], [2, _BENCH, 7, 30, 20],
                 [3, "Своя разминка", None, 0, None], [4, _BENCH, 6, None, 21]],
        "note_only": [3],
        "label_keys": [None, None, [2, None, "BENCH_PRESS", "BARBELL_BENCH_PRESS"], None],
    })
    assert client.get("/programs/new?activity_id=999").status_code == 404
    assert client.get("/programs/new?activity_id=999999999999999999999").status_code == 404
    page = client.get("/programs/new?activity_id=91")
    assert page.status_code == 200 and "Из зала" in page.text
    form = page.text.split("</form>", 1)[0]
    assert re.findall(r'data-set-count value="(\d+)"', form) == ["2", "1", "1"]
    assert re.findall(r'data-code="([^"]+)"', form) == [_BENCH, "-", _BENCH]
    assert re.findall(r'data-rest value="([^"]*)"', form) == [""] * 3
    assert 'data-reps value="8"' in form and 'data-weight value="32.5"' in form


@pytest.mark.parametrize("rows", [
    pytest.param([], id="no-exercises"),
    pytest.param([_row(pairs=())], id="no-sets"),
    pytest.param([_row(code="INVENTED")], id="unknown-code"),
    pytest.param([_row(rest="-1")], id="negative-rest"),
    pytest.param([_row(rest="1.5")], id="fractional-rest"),
    pytest.param([_row(pairs=(("1.5", "20"),))], id="fractional-reps"),
    pytest.param([_row(pairs=(("12", "20,0001"),))], id="sub-gram-weight"),
    pytest.param([_row(pairs=(("12", "NaN"),))], id="non-finite-weight"),
])
def test_invalid_drafts_do_not_publish_programs(client, tmp_path, rows):
    response = _save(client, client.get("/programs/new"), rows)
    assert response.status_code == 400
    assert not user_programs(tmp_path)


def test_non_program_paths_and_symlinks_are_never_loaded(client, tmp_path):
    directory = tmp_path / "programs"
    directory.mkdir()
    external = tmp_path / "outside.toml"
    external.write_text("Outside the programs directory", encoding="utf-8")
    (directory / "linked.toml").symlink_to(external)
    (directory / ".hidden.toml").write_text("Not a program", encoding="utf-8")
    assert not user_programs(tmp_path)
    for url in ("/programs/linked.toml/edit", "/programs/linked.toml/duplicate", "/programs/%2e%2e%2foutside.toml/edit"):
        assert client.get(url).status_code == 404
    directory.rename(tmp_path / "other-programs")
    directory.symlink_to(tmp_path / "other-programs", target_is_directory=True)
    assert _save(client, client.get("/programs/new"), [_row()]).status_code == 503
    assert external.read_text(encoding="utf-8") == "Outside the programs directory"


@pytest.mark.parametrize("rest", ["-1", "true", "1.0", '"90"'])
def test_toml_rest_requires_a_nonnegative_integer(tmp_path, rest):
    path = tmp_path / "plan.toml"
    path.write_text(f'name="Жим"\n[[exercises]]\nname="Жим"\nsets=2\nrest_seconds={rest}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="rest_seconds must be a non-negative integer"):
        load_program(path, tmp_path)


@pytest.mark.parametrize("rest", [0, 90])
def test_txt_conversion_refuses_to_drop_rest(tmp_path, rest):
    path = tmp_path / "plan.toml"
    path.write_text(f'name="Жим"\n[[exercises]]\nname="Жим"\nsets=2\nrest_seconds={rest}\n', encoding="utf-8")
    destination = path.with_suffix(".txt")
    with pytest.raises(ValueError, match="TXT cannot store rest_seconds"):
        convert_program(tmp_path, path, destination)
    assert not destination.exists()
