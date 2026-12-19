import os
import tomllib

import pytest

from garmin_train.repositories import files


def test_convert_toml_round_trip_preserves_explicit_codes_and_note_only(run_cli, tmp_path):
    source = tmp_path / "original.toml"
    source.write_text(
        'name = "Верх \\u007f 🏋️"\n'
        '[[exercises]]\nname = \'1. Жим "А" — 2 sets\'\nsets = 3\ngarmin = "BENCH_PRESS/BARBELL_BENCH_PRESS"\n'
        '[[exercises]]\nname = "Goblet Squat"\nsets = 2\ngarmin = "-"\n',
        encoding="utf-8",
    )
    original_text = source.read_text(encoding="utf-8")
    text, restored = tmp_path / "program.txt", tmp_path / "restored.toml"
    for original, destination in ((source, text), (text, restored)):
        code, _, err = run_cli("convert", original, destination)
        assert code == 0, err
    assert source.read_text(encoding="utf-8") == original_text
    assert tomllib.loads(restored.read_text(encoding="utf-8")) == tomllib.loads(original_text)


def test_convert_text_uses_set_counts_saved_codes_and_catalog(run_cli, tmp_path):
    source = tmp_path / "Upper.txt"
    source.write_text("Barbell Bench Press — 3×8 at 60 kg\nМой присед — 2 подхода\n", encoding="utf-8")
    files.save_aliases(tmp_path, {"мой присед": "SQUAT"})
    target = source.with_suffix(".toml")
    code, _, err = run_cli("convert", source, target)
    assert code == 0, err
    assert tomllib.loads(target.read_text(encoding="utf-8")) == {
        "name": "Upper",
        "exercises": [
            {"name": "Barbell Bench Press", "sets": 3, "garmin": "BENCH_PRESS/BARBELL_BENCH_PRESS"},
            {"name": "Мой присед", "sets": 2, "garmin": "SQUAT"},
        ],
    }


def test_convert_numbered_sets_follows_set_order_and_rejoins_adjacent_ranges(run_cli, tmp_path):
    source = tmp_path / "numbered.txt"
    source.write_text("# Upper\n3–4 Lat Pull-down\n1, 2, 5 Goblet Squat\n", encoding="utf-8")
    target = source.with_suffix(".toml")
    code, _, err = run_cli("convert", source, target)
    assert code == 0, err
    data = tomllib.loads(target.read_text(encoding="utf-8"))
    assert [(entry["name"], entry["sets"]) for entry in data["exercises"]] == [
        ("Goblet Squat", 2), ("Lat Pull-down", 2), ("Goblet Squat", 1),
    ]


@pytest.mark.parametrize(("text", "message"), [
    ("2 Goblet Squat\n", "write a single set number"),
    ("Goblet Squat\n", "Add a set count"),
    ("2–3 Goblet Squat\n", "exactly once"),
    ("1–3 Goblet Squat\n3–4 Lat Pull-down\n", "exactly once"),
    ("Goblet Squat — 2 [garmin=NOT_A_CODE]\n", "unknown Garmin code"),
    ("2–3 Goblet Squat — 2 sets\n", "Do not mix recorded set numbers with set counts"),
])
def test_convert_rejects_invalid_text_without_creating_output(run_cli, tmp_path, text, message):
    source, target = tmp_path / "bad.txt", tmp_path / "bad.toml"
    source.write_text(text, encoding="utf-8")
    code, _, err = run_cli("convert", source, target)
    assert code == 1 and message in err
    assert not target.exists()


def test_convert_rejects_multiline_program_name_for_text(run_cli, tmp_path):
    source, target = tmp_path / "bad.toml", tmp_path / "bad.txt"
    source.write_text('name = "Upper\\nLower"\n[[exercises]]\nname = "Goblet Squat"\nsets = 3\n', encoding="utf-8")
    code, _, err = run_cli("convert", source, target)
    assert code == 1 and "single line" in err
    assert not target.exists()


@pytest.mark.parametrize(("field", "message"), [
    ("reps = [12]", "TXT cannot store per-set reps or weight"),
    ("weight_kg = [22.5]", "TXT cannot store per-set reps or weight"),
    ("weight_kgs = [22.5]", "unknown TOML fields: weight_kgs"),
])
def test_convert_refuses_to_drop_per_set_measurements(run_cli, tmp_path, field, message):
    source, target = tmp_path / "plan.toml", tmp_path / "plan.txt"
    source.write_text('name = "Lower"\n[[exercises]]\ngarmin = "SQUAT"\nsets = 1\n' + field, encoding="utf-8")
    code, _, err = run_cli("convert", source, target)
    assert code == 1 and message in err
    assert not target.exists()


def test_convert_rejects_unsupported_destination(run_cli, tmp_path):
    source = tmp_path / "program.txt"
    source.write_text("Goblet Squat — 3 sets\n", encoding="utf-8")
    invalid = tmp_path / "other.txt"
    code, _, err = run_cli("convert", source, invalid)
    assert code == 1 and "or vice versa" in err
    assert not invalid.exists()


def test_convert_does_not_overwrite_existing_program(run_cli, tmp_path):
    source, target = tmp_path / "program.txt", tmp_path / "program.toml"
    source.write_text("Goblet Squat — 3 sets\n", encoding="utf-8")
    target.write_text("do not overwrite", encoding="utf-8")
    code, _, err = run_cli("convert", source, target)
    assert code == 1 and str(target) in err
    assert target.read_text(encoding="utf-8") == "do not overwrite"


def test_convert_never_publishes_a_partial_program(run_cli, tmp_path, monkeypatch):
    source, target = tmp_path / "program.txt", tmp_path / "program.toml"
    source.write_text("Goblet Squat — 3 sets\n", encoding="utf-8")

    def fail_to_sync(_):
        raise OSError("Disk full")

    with monkeypatch.context() as context:
        context.setattr(os, "fsync", fail_to_sync)
        code, _, err = run_cli("convert", source, target)
    assert code == 1 and "Disk full" in err
    assert list(tmp_path.iterdir()) == [source]
    code, _, err = run_cli("convert", source, target)
    assert code == 0, err
    assert tomllib.loads(target.read_text(encoding="utf-8"))["exercises"][0]["sets"] == 3
