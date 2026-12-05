import csv
import io
from unittest.mock import patch

import pytest
from garminconnect.exercises import EXERCISES

from garmin_train import handlers, programs
from garmin_train.repositories import files


def test_full_catalog_is_browsable_without_sign_in(run_cli):
    with patch.object(handlers, "_connect", side_effect=AssertionError("Catalog does not need sign-in")):
        code, out, err = run_cli("catalog", "--tsv")
    assert code == 0, err
    rows = list(csv.reader(io.StringIO(out), delimiter="\t"))
    codes = {row[0] for row in rows[1:]}
    assert len(codes) == len(rows) - 1
    for entry in EXERCISES:
        category, variant = entry["category"], entry["exercise"]
        assert (category if category == variant else f"{category}/{variant}") in codes
    assert "SLED/PULL" in codes


def test_filter_and_sort_by_muscle(run_cli):
    code, out, err = run_cli("catalog", "--sort", "muscle", "--tsv")
    assert code == 0, err
    rows = list(csv.reader(io.StringIO(out), delimiter="\t"))[1:]
    groups = [row[4].split(", ")[0] for row in rows]
    assert groups == sorted(groups, key=lambda name: (name == "—", name.casefold()))
    code, out, err = run_cli("catalog", "тяга т-грифа", "--muscle", "широчайшие", "--tsv")
    assert code == 0, err
    assert "ROW/T_BAR_ROW\tT-Bar Row\tТяга штанги с одной стороны" in out
    code, out, err = run_cli("catalog", "тяга т-грифа", "--muscle", "BICEPS")
    assert code == 0, err
    assert "No exercises found" in out
    code, _, err = run_cli("catalog", "--muscle", "неизвестно")
    assert code == 1
    assert "Unknown muscle group" in err


def test_catalog_searches_saved_aliases_without_changing_tsv_columns(run_cli, tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_TRAIN_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "132")
    files.save_aliases(tmp_path, {"присед с гирей у груди": "SQUAT/GOBLET_SQUAT"})
    code, out, err = run_cli("--lang", "ru", "catalog", "присед с гирей")
    assert code == 0, err
    assert "Гоблет-присед" in out
    assert "Также известно как: присед с гирей у груди" in out

    code, out, err = run_cli("catalog", "присед с гирей", "--tsv")
    assert code == 0, err
    headers, *rows = csv.reader(io.StringIO(out), delimiter="\t")
    assert len(headers) == 6
    assert all(len(row) == len(headers) for row in rows)
    assert rows[0][:2] == ["SQUAT/GOBLET_SQUAT", "Goblet Squat"]


def test_exact_garmin_code_ranks_above_conflicting_alias(run_cli, tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_TRAIN_HOME", str(tmp_path))
    files.save_aliases(tmp_path, {"squat": "SQUAT/BARBELL_HACK_SQUAT"})
    code, out, err = run_cli("catalog", "SQUAT", "--tsv")
    assert code == 0, err
    codes = [line.split("\t")[0] for line in out.splitlines()[1:]]
    assert codes[0] == "SQUAT"
    assert "SQUAT/BARBELL_HACK_SQUAT" in codes


@pytest.mark.parametrize(("query", "first_code"), [
    ("SQUAT", "SQUAT"),
    ("гакк-тренажёре приседания", "SQUAT"),
    ("приседания в гакк-тренажрое", "SQUAT"),
    ("barbel hack sqaut", "SQUAT/BARBELL_HACK_SQUAT"),
    ("lat raise", "LATERAL_RAISE"),
])
def test_catalog_ranks_exact_reordered_and_misspelled_queries(run_cli, tmp_path, monkeypatch, query, first_code):
    monkeypatch.setenv("GARMIN_TRAIN_HOME", str(tmp_path))
    code, out, err = run_cli("catalog", query, "--tsv")
    assert code == 0, err
    assert out.splitlines()[1].split("\t")[0] == first_code


def test_bad_garmin_translation_is_searchable_but_does_not_rename_sets(run_cli):
    code, out, err = run_cli("catalog", "скручивания с гантелями", "--tsv")
    assert code == 0, err
    assert "BENCH_PRESS/DUMBBELL_FLOOR_PRESS\tDumbbell Floor Press" in out
    _, exercises, _ = programs.parse_text_program(
        "Жим гантелей лёжа на полу\nСкручивания с гантелями\n", "Upper body", {},
    )
    assert exercises[0].code == ("BENCH_PRESS", "DUMBBELL_FLOOR_PRESS")
    assert exercises[1].code != exercises[0].code


@pytest.mark.parametrize("width", [80, 42])
def test_catalog_table_groups_exercises_and_fits_terminal_width(width, run_cli, monkeypatch):
    monkeypatch.setenv("COLUMNS", str(width))
    code, out, err = run_cli("catalog", "жим штанги лёжа на скамье с наклоном вниз", "--sort", "muscle")
    assert code == 0, err
    assert "\nChest\n" in out
    assert "BENCH_PRESS/DECLINE_BARBELL_BENCH_PRESS" in out
    assert "EN:" in out
    assert "\t" not in out
    assert max(map(len, out.splitlines())) <= width
    assert ("│" in out) == (width >= 72)
