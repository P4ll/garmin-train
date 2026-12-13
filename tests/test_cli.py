import pytest

import app
from garmin_train.repositories import files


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
def test_rejects_invalid_cli_values(run_cli, args, param):
    code, out, err = run_cli(*args)
    assert code == 2
    assert not out
    assert param in err


def test_export_reads_project_state_when_launched_from_another_directory(run_cli, tmp_path, monkeypatch):
    project = tmp_path / "checkout"
    monkeypatch.setattr(app, "__file__", str(project / "app.py"))
    monkeypatch.delenv("GARMIN_TRAIN_HOME", raising=False)
    monkeypatch.chdir(tmp_path)
    files.save_workout(project / "creds", 42, {
        "date": "2026-12-02", "activity_id": 42, "program": "Legs",
        "sets": [[1, "Squat", 8, 50, 20]],
    })

    code, _, err = run_cli("export", "2026-12-02", "2026-12-02", "out.csv")
    assert code == 0, err
    assert "2026-12-02,42,Legs,1,Squat,8,50,20" in (tmp_path / "out.csv").read_text(encoding="utf-8-sig")


def test_failed_export_leaves_no_partial_csv(run_cli, tmp_path):
    files.save_workout(tmp_path, 41, {
        "date": "2026-12-01", "activity_id": 41, "program": "Legs",
        "sets": [[1, "Squat", 8, 50, 20]],
    })
    files.save_workout(tmp_path, 42, {
        "date": "2026-12-02", "activity_id": 42, "program": "Legs", "sets": [[1, "Squat"]],
    })
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    code, _, err = run_cli("export", "2026-12-01", "2026-12-02", output_dir / "out.csv")
    assert code == 1
    assert err
    assert not list(output_dir.iterdir())

    destination = output_dir / "out.csv"
    code, _, err = run_cli("export", "2026-12-01", "2026-12-01", destination)
    assert code == 0, err
    assert "2026-12-01,41,Legs,1,Squat,8,50,20" in destination.read_text(encoding="utf-8-sig")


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
