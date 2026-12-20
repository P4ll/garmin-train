import os
import subprocess
from copy import deepcopy
from datetime import date
from pathlib import Path
from sqlite3 import OperationalError

import pytest

from garmin_train.errors import StorageError, UpstreamError
from garmin_train.handlers.cli.edit import edit_workout
from garmin_train.handlers.cli.review import review
from garmin_train.models.exercise import Exercise
from garmin_train.repository.filesystem import files
from garmin_train.repository.sqlite.journal import Journal


class Repository:
    errors = (OSError,)

    def __init__(self, failure=None):
        self.failure = failure
        self.activities = [
            {"activityId": "42", "startTimeLocal": "2026-12-02T12:00:00", "activityName": "Most recent"},
            {"activityId": 13, "startTimeLocal": "2026-12-01 15:00:00", "activityName": "Legs\x1b[31m"},
        ]
        self.opened = set()
        self.writes = []
        self.readback_attempted = False
        rows = [{"setType": "ACTIVE" if i % 2 == 0 else "REST", "messageIndex": i,
                 "duration": 15 if i % 2 == 0 else 45} for i in range(11)]
        for row in rows[::2]:
            row.update(repetitionCount=8, weight=15000)
        self.state = {"sets": {"exerciseSets": rows}, "description": "Original note"}

    def strength_activities(self, limit):
        return self.activities[:limit]

    def read_activity(self, activity_id):
        if self.writes:
            self.readback_attempted = True
            if self.failure in ("readback", "note and readback"):
                raise OSError("Read failed")
        elif self.failure == "preflight" and activity_id in self.opened:
            raise OSError("Read failed")
        self.opened.add(activity_id)
        return f"Workout {activity_id}", date(2026, 12, 2), deepcopy(self.state)

    def save_sets(self, activity_id, sets):
        self.writes.append("sets")
        if self.failure == "sets":
            raise OSError("Sets write failed")
        self.state["sets"] = deepcopy(sets)
        if self.failure == "sets applied":
            raise OSError("Sets write failed")
        if self.failure == "mismatch":
            self.state["sets"]["exerciseSets"][0]["weight"] += 10

    def save_description(self, activity_id, description):
        self.writes.append("note")
        if self.failure in ("note", "note and readback"):
            raise OSError("Note write failed")
        self.state["description"] = description
        if self.failure == "note applied":
            raise OSError("Note write failed")


def enter(monkeypatch, *answers):
    responses = iter(answers)
    monkeypatch.setattr("builtins.input", lambda _: next(responses))


@pytest.mark.parametrize(("target", "answers", "selected"), [
    pytest.param(13, ("q",), 13, id="explicit-id"),
    pytest.param(None, ("q",), 42, id="latest"),
    pytest.param("choose", ("13", "2", "q"), 13, id="choose-by-position-not-id"),
])
def test_edit_selects_workout(target, answers, selected, tmp_path, monkeypatch, capsys):
    repository = Repository()
    enter(monkeypatch, *answers)
    edit_workout(repository, Journal(tmp_path), target)
    out, err = capsys.readouterr()
    assert f"Selected workout: 2026-12-02 · Workout {selected} ({selected})" in out
    assert repository.opened == {selected}
    assert not repository.writes
    if target == "choose":
        assert "Choose a workout number from the list." in err


def test_edit_lists_recent_workouts_safely_and_quits_without_opening_one(tmp_path, monkeypatch, capsys):
    repository = Repository()
    enter(monkeypatch, "q")
    edit_workout(repository, Journal(tmp_path), "choose")
    out = capsys.readouterr().out
    assert "1. 2026-12-02 · Most recent (42)" in out
    assert r"2. 2026-12-01 · Legs\x1b[31m (13)" in out
    assert "\x1b" not in out
    assert not repository.opened
    assert not repository.writes


@pytest.mark.parametrize("target", [None, "choose"])
def test_edit_has_no_workout_to_select(target, tmp_path, monkeypatch, capsys):
    repository = Repository()
    repository.activities = []
    enter(monkeypatch)
    edit_workout(repository, Journal(tmp_path), target)
    assert "No strength workouts found." in capsys.readouterr().out
    assert not repository.opened
    assert not repository.writes


@pytest.mark.parametrize(("selection", "changed"), [("2-5", (2, 3, 4, 5)), ("2, 4-5", (2, 4, 5))])
def test_review_assigns_only_valid_groups_and_keeps_individual_measures(
    selection, changed, tmp_path, monkeypatch, capsys,
):
    repository = Repository()
    original = deepcopy(repository.state["sets"]["exerciseSets"])
    exercises = [Exercise("Goblet squat", None, ("SQUAT", "GOBLET_SQUAT")), Exercise("Other", None, None)]
    enter(monkeypatch, "1-6 0", "6, 7 1", "6,,2 1", "6-5 1", "5-6 99", "5-6 1 12",
          f"{selection} 1", "1 0 11 25", "show", "save")
    review(repository, Journal(tmp_path), 42, ("Legs", exercises), preview=False)
    out, err = capsys.readouterr()
    for invalid in ("6, 7", "6,,2", "6-5"):
        assert f"Invalid set number or range: {invalid}." in err
    assert "No such set or exercise" in err
    assert "Set groups only accept an exercise number." in err
    assert "Sets cannot be matched unambiguously" in out
    assert "Set 2: Unknown → Goblet squat; reps 8, kg 15.0" in out
    original[0].update(repetitionCount=11, weight=25000)
    for number in changed:
        original[(number - 1) * 2]["exercises"] = [
            {"category": "SQUAT", "name": "GOBLET_SQUAT", "probability": 100.0},
        ]
    assert repository.state["sets"]["exerciseSets"] == original
    assert repository.writes == ["sets"]


def test_failed_preflight_creates_no_backup(tmp_path, monkeypatch, capsys):
    repository = Repository("preflight")
    enter(monkeypatch, "measure 1 10", "save")

    with pytest.raises(UpstreamError, match="Could not read workout sets from Garmin"):
        edit_workout(repository, Journal(tmp_path), 42)

    assert not repository.writes
    assert not (tmp_path / "backups").exists()
    assert "Restore with:" not in capsys.readouterr().err


@pytest.mark.parametrize(("failure", "writes", "status", "error"), [
    ("sets", ["sets"], "unchanged/unchanged", "Could not save the changes in Garmin"),
    ("sets applied", ["sets"], "confirmed/unchanged", "Could not save the changes in Garmin"),
    ("note", ["sets", "note"], "confirmed/unchanged", "Could not save the changes in Garmin"),
    ("note applied", ["sets", "note"], "confirmed/confirmed", "Could not save the changes in Garmin"),
    ("note and readback", ["sets", "note"], "unknown/unknown", "Could not save the changes in Garmin"),
    ("readback", ["sets", "note"], "unknown/unknown", "Could not read workout sets from Garmin"),
    ("mismatch", ["sets", "note"], "unknown/confirmed", "did not confirm the changes"),
    ("journal", ["sets", "note"], "confirmed/confirmed", "local data could not be saved"),
    ("aliases", ["sets", "note"], "confirmed/confirmed", "local data could not be saved"),
])
def test_save_failure_reports_only_readback_state(failure, writes, status, error, tmp_path, monkeypatch, capsys):
    repository = Repository(failure)
    before = deepcopy(repository.state)
    exercises = [Exercise("My squat", 1, None), Exercise("Custom", 5, None)]
    if failure == "journal":
        def fail_journal(*args):
            raise OperationalError("Local save failed")

        monkeypatch.setattr(Journal, "save", fail_journal)
    elif failure == "aliases":
        def fail_aliases(*args):
            raise OSError("Local save failed")

        monkeypatch.setattr(files, "save_aliases", fail_aliases)
    enter(monkeypatch, "code 1 SQUAT/GOBLET_SQUAT", "save")
    exception = StorageError if failure in ("journal", "aliases") else UpstreamError
    with pytest.raises(exception, match=error):
        review(repository, Journal(tmp_path), 42, ("Legs", exercises), preview=False)
    out, err = capsys.readouterr()
    assert repository.opened == {42}
    assert repository.readback_attempted
    assert repository.writes == writes
    backup, = (tmp_path / "backups").glob("*.json")
    recovery = files.read_json(backup)
    assert recovery["activity_id"] == 42
    assert recovery["before"] == before
    assert recovery["prior"] is None
    assert f"Backup: {backup}" in out
    assert "Garmin confirmed the update" not in out
    sets, note = status.split("/")
    assert f"Garmin readback — sets: {sets}; note: {note}." in err
    assert "uv run app.py restore" in err and str(backup) in err
    assert not files.read_aliases(tmp_path)
    journal = Journal(tmp_path).read(42)
    if failure == "aliases":
        assert journal["revision"] == recovery["revision"]
        assert journal["sets"][0] == [1, "My squat", 8, 15, 15]
    else:
        assert journal is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell recovery command")
@pytest.mark.parametrize("directory", ["spaces ' and $", "controls \x1b and newline\n"])
def test_restore_command_copies_the_exact_backup_and_home(directory, tmp_path, monkeypatch, capsys):
    root = tmp_path / directory
    repository = Repository("sets")
    enter(monkeypatch, "measure 1 10", "save")
    with pytest.raises(UpstreamError, match="Could not save the changes in Garmin"):
        edit_workout(repository, Journal(root), 42)
    out, err = capsys.readouterr()
    command, = [line.removeprefix("Restore with: ") for line in err.splitlines() if line.startswith("Restore with: ")]
    assert "\x1b" not in out + err
    rendered = subprocess.run(
        ["sh", "-c", 'uv() { printf "%s\\0" "$GARMIN_TRAIN_HOME" "$@"; }\n' + command],
        check=True, capture_output=True,
    )
    home, run, script, restore, filename, empty = rendered.stdout.split(b"\0")
    assert Path(os.fsdecode(home)) == root
    assert (run, script, restore, empty) == (b"run", b"app.py", b"restore", b"")
    backup, = (root / "backups").glob("*.json")
    assert Path(os.fsdecode(filename)) == backup
