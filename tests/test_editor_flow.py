import os
import subprocess
from copy import deepcopy
from datetime import date
from pathlib import Path
from sqlite3 import OperationalError

import pytest

from garmin_train.edit import edit_workout
from garmin_train.programs import Exercise
from garmin_train.repositories import files
from garmin_train.review import review


class Repository:
    def __init__(self, failure=None):
        self.failure = failure
        self.activities = [
            {"activityId": "42", "startTimeLocal": "2026-12-02T12:00:00", "activityName": "Most recent"},
            {"activityId": 13, "startTimeLocal": "2026-12-01 15:00:00", "activityName": "Legs\x1b[31m"},
        ]
        self.reads, self.queries, self.writes = [], [], []
        rows = [{"setType": "ACTIVE" if i % 2 == 0 else "REST", "messageIndex": i,
                 "duration": 15 if i % 2 == 0 else 45} for i in range(11)]
        for row in rows[::2]:
            row.update(repetitionCount=8, weight=15000)
        self.state = {"sets": {"exerciseSets": rows}, "description": "Original note"}

    def strength_activities(self, limit):
        self.queries.append(limit)
        return self.activities[:limit]

    def read_activity(self, activity_id):
        self.reads.append(activity_id)
        if (self.failure == "preflight" and len(self.reads) == 2
                or self.failure in ("readback", "note and readback") and len(self.reads) == 3):
            raise OSError("Read failed")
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


@pytest.mark.parametrize(("target", "answers", "queries", "reads"), [
    (13, ("q",), [], [13]),
    (None, ("q",), [1], [42]),
    ("choose", ("13", "2", "q"), [20], [13]),
    ("choose", ("q",), [20], []),
])
def test_edit_selects_workout(target, answers, queries, reads, tmp_path, monkeypatch, capsys):
    repository = Repository()
    enter(monkeypatch, *answers)
    edit_workout(repository, tmp_path, target)
    out, err = capsys.readouterr()
    assert repository.queries == queries
    assert repository.reads == reads
    assert not repository.writes
    if target == "choose":
        assert "1. 2026-12-02 · Most recent (42)" in out
        assert r"2. 2026-12-01 · Legs\x1b[31m (13)" in out
        assert "\x1b" not in out
    if target == "choose" and answers[0] == "13":
        assert "Choose a workout number from the list." in err


@pytest.mark.parametrize("target", [None, "choose"])
def test_edit_has_no_workout_to_select(target, tmp_path, monkeypatch, capsys):
    repository = Repository()
    repository.activities = []
    enter(monkeypatch)
    edit_workout(repository, tmp_path, target)
    assert "No strength workouts found." in capsys.readouterr().out
    assert not repository.reads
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
    review(repository, tmp_path, 42, ("Legs", exercises), preview=False)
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

    with pytest.raises(OSError, match="Read failed"):
        edit_workout(repository, tmp_path, 42)

    assert not repository.writes
    assert not (tmp_path / "backups").exists()
    assert "Restore with:" not in capsys.readouterr().err


@pytest.mark.parametrize(("failure", "writes", "reads", "status", "error"), [
    ("sets", ["sets"], 3, "unchanged/unchanged", "Sets write failed"),
    ("sets applied", ["sets"], 3, "confirmed/unchanged", "Sets write failed"),
    ("note", ["sets", "note"], 3, "confirmed/unchanged", "Note write failed"),
    ("note applied", ["sets", "note"], 3, "confirmed/confirmed", "Note write failed"),
    ("note and readback", ["sets", "note"], 3, "unknown/unknown", "Note write failed"),
    ("readback", ["sets", "note"], 3, "unknown/unknown", "Read failed"),
    ("mismatch", ["sets", "note"], 3, "unknown/confirmed", "did not confirm the changes"),
    ("journal", ["sets", "note"], 3, "confirmed/confirmed", "Local save failed"),
    ("aliases", ["sets", "note"], 3, "confirmed/confirmed", "Local save failed"),
])
def test_save_failure_reports_only_readback_state(failure, writes, reads, status, error, tmp_path, monkeypatch, capsys):
    repository = Repository(failure)
    exercises = [Exercise("Goblet squat", 1, ("SQUAT", "GOBLET_SQUAT")), Exercise("Custom", 5, None)]
    if failure in ("journal", "aliases"):
        def fail_local(*args):
            raise (OperationalError if failure == "journal" else OSError)("Local save failed")

        monkeypatch.setattr(files, f"save_{'workout' if failure == 'journal' else 'aliases'}", fail_local)
    enter(monkeypatch, "code 1 SQUAT/GOBLET_SQUAT", "save")
    with pytest.raises((OSError, OperationalError, ValueError), match=error):
        review(repository, tmp_path, 42, ("Legs", exercises), preview=False)
    out, err = capsys.readouterr()
    assert repository.reads == [42] * reads
    assert repository.writes == writes
    backup, = (tmp_path / "backups").glob("*.json")
    assert f"Backup: {backup}" in out
    assert "Garmin confirmed the update" not in out
    sets, note = status.split("/")
    assert f"Garmin readback — sets: {sets}; note: {note}." in err
    assert "uv run app.py restore" in err and str(backup) in err
    assert (files.read_workout(tmp_path, 42) is not None) == (failure == "aliases")


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell recovery command")
@pytest.mark.parametrize("directory", ["spaces ' and $", "controls \x1b and newline\n"])
def test_restore_command_copies_the_exact_backup_and_home(directory, tmp_path, monkeypatch, capsys):
    root = tmp_path / directory
    repository = Repository("sets")
    enter(monkeypatch, "measure 1 10", "save")
    with pytest.raises(OSError, match="Sets write failed"):
        edit_workout(repository, root, 42)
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
