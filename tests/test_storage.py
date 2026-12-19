import json
import os
import sqlite3
import stat
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from garmin_train.repositories import files, garmin


def _log(activity_id, **changes):
    return {"activity_id": activity_id, "date": "2026-12-02", "program": "Ноги",
            "sets": [[4, "Присед", 8, 50, None], [2, "Жим", 10, 22.5, 17]]} | changes


def _legacy_log(root, log):
    directory = root / "workouts"
    directory.mkdir(exist_ok=True)
    path = directory / f"{log['activity_id']}.json"
    path.write_text(json.dumps(log), encoding="utf-8")
    return path


def test_migration_preserves_optional_fields_order_and_source_without_resurrecting(tmp_path):
    legacy = _log(42, label_keys=[[17, None, "SQUAT", "GOBLET_SQUAT"], None], revision="edited")
    source = _legacy_log(tmp_path, legacy)
    source_bytes = source.read_bytes()
    empty = _log(43, sets=[])
    del empty["program"]
    _legacy_log(tmp_path, empty)

    assert files.read_workout(tmp_path, 42) == legacy
    assert {log["activity_id"]: log for log in files.workout_logs(tmp_path)} == {42: legacy, 43: empty}

    files.save_workout(tmp_path, 42, None)
    files.save_workout(tmp_path, 43, None)
    _legacy_log(tmp_path, _log(44))
    assert files.read_workout(tmp_path, 42) is None
    assert not list(files.workout_logs(tmp_path))
    assert source.read_bytes() == source_bytes
    with files.training_database(tmp_path) as db:
        assert not db.execute("pragma foreign_key_check").fetchall()


def test_failed_migration_rolls_back_and_can_retry(tmp_path):
    old_source = _legacy_log(tmp_path, _log(41))
    bad_source = _legacy_log(tmp_path, _log(42))
    bad_source.write_text("{", encoding="utf-8")

    with pytest.raises(json.JSONDecodeError):
        files.read_workout(tmp_path, 41)

    old_source.rename(old_source.with_suffix(".preserved"))
    repaired = _log(42, sets=[], label_keys=[])
    _legacy_log(tmp_path, repaired)
    assert list(files.workout_logs(tmp_path)) == [repaired]


@pytest.mark.parametrize(("current", "metadata"), [
    pytest.param(_log(42), {}, id="legacy"),
    pytest.param(_log(42, revision="original-edit", label_keys=[None, None], program="New title"),
                 {"revision": "original-edit"}, id="matching-revision"),
])
def test_preexisting_json_backup_restores_prior_after_migration(tmp_path, monkeypatch, run_cli, current, metadata):
    prior = _log(42)
    legacy = _legacy_log(tmp_path, current)
    before = {"sets": {"exerciseSets": [{"setType": "ACTIVE", "repetitionCount": 8}]}, "description": "Before"}
    after = before | {"description": "After"}
    backup = tmp_path / "restore.json"
    contents = {"activity_id": 42, "before": before, "after": after, "prior": prior} | metadata
    backup.write_text(json.dumps(contents), encoding="utf-8")
    backup_bytes = backup.read_bytes()
    notes = {42: [after["description"]]}

    class GarminActivity:
        def get_activity(self, activity_id):
            return {"activityTypeDTO": {"typeKey": "strength_training"}, "startTimeLocal": prior["date"],
                    "description": notes[activity_id][-1]}

        def get_activity_exercise_sets(self, activity_id):
            return after["sets"]

        def set_activity_description(self, activity_id, description):
            notes[activity_id].append(description)

    repository = garmin.GarminRepository(GarminActivity())
    monkeypatch.setattr(garmin.GarminRepository, "resume", lambda _: repository)

    code, _, err = run_cli("restore", backup, answers="restore\n")

    assert code == 0, err
    assert notes == {42: ["After", "Before"]}
    assert files.read_workout(tmp_path, 42) == prior
    assert files.read_json(legacy) == current
    assert backup.read_bytes() == backup_bytes


def test_failed_replacement_keeps_the_previous_workout(tmp_path):
    original = _log(42, revision="before")
    files.save_workout(tmp_path, 42, original)
    invalid = _log(42, program="After", sets=[[1, "Squat", 8, 20, None], [2, "Press", 8, float("nan"), None]])

    with pytest.raises(ValueError, match="Out of range float"):
        files.save_workout(tmp_path, 42, invalid)

    assert files.read_workout(tmp_path, 42) == original
    replacement = _log(42, sets=[], label_keys=[])
    files.save_workout(tmp_path, 42, replacement)
    assert files.read_workout(tmp_path, 42) == replacement
    assert not (tmp_path / "workouts").exists()


def test_database_context_commits_rolls_back_enforces_foreign_keys_and_closes(tmp_path):
    with files.training_database(tmp_path) as db:
        db.execute("create table calendar (activity_id integer references workouts(activity_id))")
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        db.execute("select 1")

    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), files.training_database(tmp_path) as db:
        db.execute("create table rolled_back (id integer)")
        db.execute("insert into calendar values (42)")

    with files.training_database(tmp_path) as db:
        assert db.execute("select * from calendar").fetchall() == []
        assert db.execute("select name from sqlite_master where name = 'rolled_back'").fetchone() is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_database_uses_private_permissions_on_create_and_reopen(tmp_path):
    database = tmp_path / "training.sqlite3"
    assert files.read_workout(tmp_path, 42) is None
    assert stat.S_IMODE(database.stat().st_mode) == 0o600
    database.chmod(0o666)
    assert files.read_workout(tmp_path, 42) is None
    assert stat.S_IMODE(database.stat().st_mode) == 0o600


def test_concurrent_first_launches_import_and_keep_independent_writes(tmp_path):
    legacy = _log(42, revision="old")
    _legacy_log(tmp_path, legacy)
    logs = [_log(num) for num in range(43, 47)]
    start = Barrier(len(logs))

    def save(log):
        start.wait(timeout=5)
        with files.lock_workout(tmp_path, log["activity_id"]):
            files.save_workout(tmp_path, log["activity_id"], log)

    with ThreadPoolExecutor(max_workers=len(logs)) as pool:
        list(pool.map(save, logs))

    assert {log["activity_id"]: log for log in files.workout_logs(tmp_path)} == {
        log["activity_id"]: log for log in [legacy, *logs]
    }


def test_failed_json_replace_keeps_previous_record_without_leaving_temp_files(tmp_path):
    path = tmp_path / "state.json"
    previous = {"program": "Ноги"}
    files.write_json(path, previous)
    with pytest.raises(ValueError, match="Out of range float"):
        files.write_json(path, {"invalid": float("nan")})
    assert files.read_json(path) == previous
    assert list(tmp_path.iterdir()) == [path]


def test_failed_json_publish_preserves_destination_and_removes_temp_file(tmp_path):
    destination = tmp_path / "state.json"
    destination.mkdir()
    with pytest.raises(OSError):
        files.write_json(destination, {"program": "Ноги"})
    assert destination.is_dir()
    assert list(tmp_path.iterdir()) == [destination]
