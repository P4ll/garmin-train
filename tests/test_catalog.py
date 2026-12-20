import csv
import io

import pytest
from garminconnect.exercises import EXERCISES

from garmin_train.repository.filesystem import files
from garmin_train.services.programs.program_format import parse_text_program


def _catalog_tsv(run_cli, *args):
    code, out, err = run_cli("catalog", *args, "--tsv")
    assert code == 0, err
    header, *rows = csv.reader(io.StringIO(out), delimiter="\t")
    assert len(header) == 6
    for row in rows:
        assert len(row) == len(header), row
    return rows


def test_full_catalog_is_browsable_without_sign_in(run_cli, no_garmin):
    rows = _catalog_tsv(run_cli)
    codes = {row[0] for row in rows}
    assert len(codes) == len(rows)
    for entry in EXERCISES:
        category, variant = entry["category"], entry["exercise"]
        assert (category if category == variant else f"{category}/{variant}") in codes
    assert "SLED/PULL" in codes


def test_catalog_sorts_by_primary_muscle(run_cli):
    rows = _catalog_tsv(run_cli, "--sort", "muscle")
    groups = [row[4].split(", ")[0] for row in rows]
    assert "Chest" in groups and "—" in groups
    assert groups == sorted(groups, key=lambda name: (name == "—", name.casefold()))


@pytest.mark.parametrize("muscle", ["широчайшие", "LATS"])
def test_catalog_matches_any_primary_muscle_by_name_or_code(run_cli, muscle):
    rows = _catalog_tsv(run_cli, "тяга т-грифа", "--muscle", muscle)
    assert ["ROW/T_BAR_ROW", "T-Bar Row", "Тяга штанги с одной стороны"] in [row[:3] for row in rows]


def test_catalog_excludes_exercises_outside_selected_muscle(run_cli):
    code, out, err = run_cli("catalog", "тяга т-грифа", "--muscle", "BICEPS")
    assert code == 0, err
    assert "No exercises found" in out


def test_catalog_rejects_unknown_muscle(run_cli):
    code, _, err = run_cli("catalog", "--muscle", "неизвестно")
    assert code == 1
    assert "Unknown muscle group" in err


def test_catalog_searches_saved_aliases_without_changing_tsv_columns(run_cli, tmp_path, monkeypatch):
    monkeypatch.setenv("COLUMNS", "132")
    files.save_aliases(tmp_path, {"присед с гирей у груди": "SQUAT/GOBLET_SQUAT"})
    code, out, err = run_cli("--lang", "ru", "catalog", "присед с гирей")
    assert code == 0, err
    assert "Гоблет-присед" in out
    assert "Также известно как: присед с гирей у груди" in out

    rows = _catalog_tsv(run_cli, "присед с гирей")
    assert rows[0][:2] == ["SQUAT/GOBLET_SQUAT", "Goblet Squat"]


def test_exact_garmin_code_ranks_above_conflicting_alias(run_cli, tmp_path):
    files.save_aliases(tmp_path, {"squat": "SQUAT/BARBELL_HACK_SQUAT"})
    codes = [row[0] for row in _catalog_tsv(run_cli, "SQUAT")]
    assert codes[0] == "SQUAT"
    assert "SQUAT/BARBELL_HACK_SQUAT" in codes


@pytest.mark.parametrize(("query", "first_code"), [
    ("гакк-тренажёре приседания", "SQUAT"),
    ("приседания в гакк-тренажрое", "SQUAT"),
    ("barbel hack sqaut", "SQUAT/BARBELL_HACK_SQUAT"),
    ("lat raise", "LATERAL_RAISE"),
])
def test_catalog_ranks_exact_reordered_and_misspelled_queries(run_cli, query, first_code):
    rows = _catalog_tsv(run_cli, query)
    assert rows[0][0] == first_code


def test_bad_garmin_translation_is_searchable_but_does_not_rename_sets(run_cli):
    rows = _catalog_tsv(run_cli, "скручивания с гантелями")
    assert ["BENCH_PRESS/DUMBBELL_FLOOR_PRESS", "Dumbbell Floor Press"] in [row[:2] for row in rows]
    _, exercises, _ = parse_text_program(
        "Жим гантелей лёжа на полу\nСкручивания с гантелями\n", "Upper body", {}, files.exercise_catalog(),
    )
    assert exercises[0].code == ("BENCH_PRESS", "DUMBBELL_FLOOR_PRESS")
    assert exercises[1].code != exercises[0].code


@pytest.mark.parametrize(("width", "columns"), [(80, True), (42, False)])
def test_catalog_table_groups_exercises_and_fits_terminal_width(width, columns, run_cli, monkeypatch):
    monkeypatch.setenv("COLUMNS", str(width))
    code, out, err = run_cli("catalog", "жим штанги лёжа на скамье с наклоном вниз", "--sort", "muscle")
    assert code == 0, err
    assert "\nChest\n" in out
    assert "BENCH_PRESS/DECLINE_BARBELL_BENCH_PRESS" in out
    assert "EN:" in out
    assert "\t" not in out
    assert max(map(len, out.splitlines())) <= width
    assert ("│" in out) == columns
