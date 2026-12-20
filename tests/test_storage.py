import json
import os
import sqlite3
import stat
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from garmin_train.repository.filesystem import files
from garmin_train.repository.garmin import garmin
from garmin_train.repository.sqlite import chats, database
from garmin_train.repository.sqlite.journal import Journal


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

    assert Journal(tmp_path).read(42) == legacy
    assert {log["activity_id"]: log for log in Journal(tmp_path).logs()} == {42: legacy, 43: empty}

    Journal(tmp_path).save(42, None)
    Journal(tmp_path).save(43, None)
    _legacy_log(tmp_path, _log(44))
    assert Journal(tmp_path).read(42) is None
    assert not Journal(tmp_path).logs()
    assert source.read_bytes() == source_bytes
    with database.read_transaction(tmp_path) as db:
        assert not db.execute("pragma foreign_key_check").fetchall()


def test_unversioned_database_keeps_sqlite_values_instead_of_reimporting_json(tmp_path):
    legacy = _legacy_log(tmp_path, _log(42, program="Stale JSON"))
    _legacy_log(tmp_path, _log(41))
    legacy_bytes = legacy.read_bytes()
    path = tmp_path / "training.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            create table storage_migrations (name text primary key);
            insert into storage_migrations values ('workout-json-v1');
            create table workouts (activity_id integer primary key, date text not null, details text not null);
            insert into workouts values (42, '2026-12-02', '{"program":"Updated in SQLite","revision":"saved"}');
            create table workout_sets (
                activity_id integer not null references workouts(activity_id) on delete cascade,
                position integer not null,
                payload text not null,
                primary key (activity_id, position)
            );
            insert into workout_sets values (42, 0, '[4,"Squat",8,50,null]');
            create table coach_turns (
                id integer primary key, chat text not null, question text not null, answer text not null,
                created text not null default (datetime('now', 'localtime'))
            );
            insert into coach_turns values (10, 'training', 'Question', 'Answer', '2026-12-02 20:10:00');
        """)

    journal = Journal(tmp_path)
    assert journal.logs() == [_log(42, program="Updated in SQLite", revision="saved", sets=[[4, "Squat", 8, 50, None]])]
    assert chats.conversations(tmp_path) == [("training", "Question", "2026-12-02 20:10:00")]
    assert chats.messages(tmp_path, "training") == [("user", "Question"), ("assistant", "Answer")]
    assert legacy.read_bytes() == legacy_bytes
    journal.save(42, None)
    with database.read_transaction(tmp_path) as db:
        assert db.execute("pragma user_version").fetchone()[0] > 0
        assert db.execute("select activity_id from workout_sets").fetchall() == []
    assert journal.logs() == []


@pytest.mark.parametrize("connect", [database.read_transaction, database.write_transaction, database.database_backup])
def test_future_database_version_is_refused_without_modifying_contents(tmp_path, connect):
    path = tmp_path / "training.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.execute("pragma user_version = 999")
    original = path.read_bytes()

    with pytest.raises(sqlite3.DatabaseError, match="schema version: 999"), connect(tmp_path):
        pytest.fail("Opened an unsupported database")

    assert path.read_bytes() == original


def test_failed_migration_rolls_back_and_can_retry(tmp_path):
    old_source = _legacy_log(tmp_path, _log(41))
    bad_source = _legacy_log(tmp_path, _log(42))
    bad_source.write_text("{", encoding="utf-8")

    with pytest.raises(json.JSONDecodeError):
        Journal(tmp_path).read(41)

    with closing(sqlite3.connect(tmp_path / "training.sqlite3")) as db:
        assert db.execute("pragma user_version").fetchone() == (0,)
        assert db.execute("select name from sqlite_master where type = 'table'").fetchall() == []

    old_source.rename(old_source.with_suffix(".preserved"))
    repaired = _log(42, sets=[], label_keys=[])
    _legacy_log(tmp_path, repaired)
    assert Journal(tmp_path).logs() == [repaired]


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
    assert Journal(tmp_path).read(42) == prior
    assert files.read_json(legacy) == current
    assert backup.read_bytes() == backup_bytes


def test_failed_replacement_keeps_the_previous_workout(tmp_path):
    original = _log(42, revision="before")
    Journal(tmp_path).save(42, original)
    invalid = _log(42, program="After", sets=[[1, "Squat", 8, 20, None], [2, "Press", 8, float("nan"), None]])

    with pytest.raises(ValueError, match="Out of range float"):
        Journal(tmp_path).save(42, invalid)

    assert Journal(tmp_path).read(42) == original
    replacement = _log(42, sets=[], label_keys=[])
    Journal(tmp_path).save(42, replacement)
    assert Journal(tmp_path).read(42) == replacement
    assert not (tmp_path / "workouts").exists()


def test_database_context_commits_rolls_back_enforces_foreign_keys_and_closes(tmp_path):
    with database.write_transaction(tmp_path) as db:
        db.execute("create table calendar (activity_id integer references workouts(activity_id))")
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        db.execute("select 1")

    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), database.write_transaction(tmp_path) as db:
        db.execute("create table rolled_back (id integer)")
        db.execute("insert into calendar values (42)")

    with database.read_transaction(tmp_path) as db:
        assert db.execute("select * from calendar").fetchall() == []
        assert db.execute("select name from sqlite_master where name = 'rolled_back'").fetchone() is None


def test_readers_see_committed_workout_while_a_writer_is_active(tmp_path):
    journal = Journal(tmp_path)
    original = _log(42)
    journal.save(42, original)

    with ThreadPoolExecutor(max_workers=1) as pool, database.write_transaction(tmp_path) as writer:
        writer.execute("update workout_sets set payload = '[4,\"Squat\",8,80,null]' where position = 0")
        assert pool.submit(journal.read, 42).result(timeout=2) == original

    assert journal.read(42) == original | {"sets": [[4, "Squat", 8, 80, None], original["sets"][1]]}


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_database_uses_private_permissions_on_create_and_reopen(tmp_path):
    database = tmp_path / "training.sqlite3"
    assert Journal(tmp_path).read(42) is None
    assert stat.S_IMODE(database.stat().st_mode) == 0o600
    database.chmod(0o666)
    assert Journal(tmp_path).read(42) is None
    assert stat.S_IMODE(database.stat().st_mode) == 0o600


def test_concurrent_first_launches_import_and_keep_independent_writes(tmp_path):
    legacy = _log(42, revision="old")
    _legacy_log(tmp_path, legacy)
    logs = [_log(num) for num in range(43, 47)]
    start = Barrier(len(logs))

    def save(log):
        start.wait(timeout=5)
        with files.lock_workout(tmp_path, log["activity_id"]):
            Journal(tmp_path).save(log["activity_id"], log)

    with ThreadPoolExecutor(max_workers=len(logs)) as pool:
        list(pool.map(save, logs))

    assert {log["activity_id"]: log for log in Journal(tmp_path).logs()} == {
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
