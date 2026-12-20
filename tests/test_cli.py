import csv

import pytest

import app
from garmin_train.repository.filesystem import files
from garmin_train.repository.sqlite.journal import Journal


@pytest.mark.parametrize(("args", "command"), [
    (("-h",), "activities"),
    (("edit", "-h"), "ACTIVITY"),
    (("review", "-h"), "--preview"),
])
def test_help_accepts_short_flag(run_cli, args, command):
    code, out, err = run_cli(*args)
    assert code == 0, err
    assert command in out


@pytest.mark.parametrize(("args", "param"), [
    (("review", "not-an-id", "--program", "program.toml"), "ACTIVITY"),
    (("review", "0"), "ACTIVITY"),
    (("review", "--", "-1"), "ACTIVITY"),
    (("review",), "ACTIVITY"),
    (("edit", "0"), "ACTIVITY"),
    (("export", "2026-02-30", "2026-03-01", "out.csv"), "START"),
    (("catalog", "--sort", "unknown"), "--sort"),
    (("--lang", "invalid", "programs"), "--lang"),
])
def test_rejects_invalid_cli_values(run_cli, args, param, tmp_path, monkeypatch, no_garmin):
    monkeypatch.chdir(tmp_path)
    code, out, err = run_cli(*args)
    assert code == 2
    assert not out
    assert param in err
    assert not (tmp_path / "out.csv").exists()


def test_export_reads_project_state_when_launched_from_another_directory(run_cli, tmp_path, monkeypatch):
    project = tmp_path / "checkout"
    monkeypatch.setattr(app, "__file__", str(project / "app.py"))
    monkeypatch.delenv("GARMIN_TRAIN_HOME", raising=False)
    monkeypatch.chdir(tmp_path)
    Journal(project / "creds").save(42, {
        "date": "2026-12-02", "activity_id": 42, "program": "Legs",
        "sets": [[1, "Squat", 8, 50, 20]],
    })

    code, _, err = run_cli("export", "2026-12-02", "2026-12-02", "out.csv")
    assert code == 0, err
    with (tmp_path / "out.csv").open(encoding="utf-8-sig", newline="") as output:
        assert list(csv.reader(output)) == [
            ["date", "activity_id", "program", "set", "exercise", "reps", "weight_kg", "duration_sec"],
            ["2026-12-02", "42", "Legs", "1", "Squat", "8", "50", "20"],
        ]


def test_export_keeps_spreadsheet_formulas_as_text_without_changing_the_journal(run_cli, tmp_path):
    workout = {
        "date": "2026-12-02", "activity_id": 42, "program": " =1+1",
        "sets": [[1, "+12", 8, 50, 20], [2, "-2", 6, 55, 20], [3, "@SUM(1,2)", 4, 60, 20]],
    }
    Journal(tmp_path).save(42, workout)
    path = tmp_path / "out.csv"
    code, _, err = run_cli("export", "2026-12-02", "2026-12-02", path)

    assert code == 0, err
    with path.open(encoding="utf-8-sig", newline="") as output:
        assert [(row["program"], row["exercise"]) for row in csv.DictReader(output)] == [
            ("' =1+1", "'+12"), ("' =1+1", "'-2"), ("' =1+1", "'@SUM(1,2)"),
        ]
    assert Journal(tmp_path).read(42) == workout


def test_failed_export_leaves_no_partial_csv(run_cli, tmp_path):
    Journal(tmp_path).save(41, {
        "date": "2026-12-01", "activity_id": 41, "program": "Legs",
        "sets": [[1, "Squat", 8, 50, 20]],
    })
    Journal(tmp_path).save(42, {
        "date": "2026-12-02", "activity_id": 42, "program": "Legs", "sets": [[1, "Squat"]],
    })
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    destination = output_dir / "out.csv"
    code, _, err = run_cli("export", "2026-12-01", "2026-12-02", destination)
    assert code == 1
    assert err
    assert not list(output_dir.iterdir())

    code, _, err = run_cli("export", "2026-12-01", "2026-12-01", destination)
    assert code == 0, err
    with destination.open(encoding="utf-8-sig", newline="") as output:
        row, = csv.DictReader(output)
    assert row == {
        "date": "2026-12-01", "activity_id": "41", "program": "Legs", "set": "1",
        "exercise": "Squat", "reps": "8", "weight_kg": "50", "duration_sec": "20",
    }


def test_csv_does_not_replace_a_destination_created_during_export(tmp_path):
    destination = tmp_path / "out.csv"

    def rows():
        yield ("first row",)
        destination.write_text("another export", encoding="utf-8")
        yield ("last row",)

    with pytest.raises(FileExistsError):
        files.write_csv(destination, rows())
    assert destination.read_text(encoding="utf-8") == "another export"
    assert list(tmp_path.iterdir()) == [destination]
