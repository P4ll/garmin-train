from datetime import date

import pytest

from garmin_train.domain.progress import (
    DayProgress,
    exercise_progress,
    exercise_sessions,
)
from garmin_train.repositories import files

DAY = date(2026, 12, 2)
CODE = ("BENCH_PRESS", "BARBELL_BENCH_PRESS")
OTHER_CODE = ("BENCH_PRESS", "DUMBBELL_BENCH_PRESS")


def workout(number, day, rows):
    return {
        "date": day,
        "activity_id": number,
        "sets": [[index, label, reps, weight, None] for index, (label, reps, weight, _) in enumerate(rows, 1)],
        "note_only": [],
        "label_keys": [[index, None, *code] if code else None
                       for index, (_, _, _, code) in enumerate(rows, 1)],
    }


def test_progress_excludes_other_codes_and_reports_partial_volume():
    workouts = [
        workout(1, "2026-12-01", [("Bench Press", 10, 100, CODE)]),
        workout(2, "2026-12-02", [("Жим лёжа", 6, 60, CODE), ("Bench press", 12, 30, OTHER_CODE),
                                  ("Жим лёжа", 7, None, CODE)]),
        workout(3, "2026-12-02", [("Barbell Bench Press", 8, 60, CODE), ("Bench press", 12, 50, None)]),
    ]
    sessions = exercise_sessions(workouts, "bench press", catalog=files.exercise_catalog(), start=DAY, end=DAY, code=CODE)
    assert exercise_progress(sessions) == [DayProgress(DAY, (60, 8), 1440, True)]


def test_unmeasured_session_has_no_fabricated_volume():
    workouts = [workout(1, "2026-12-02", [("Bench press", None, 50, None), ("Bench press", 8, None, None)])]
    sessions = exercise_sessions(workouts, "bench press", catalog=files.exercise_catalog(), start=DAY, end=DAY)
    assert exercise_progress(sessions) == [DayProgress(DAY, None, None, True)]


def test_same_display_name_is_not_enough_to_merge_different_exercises():
    workouts = [workout(1, "2026-12-02", [("Bench press", 10, 60, CODE), ("Bench press", 10, 40, OTHER_CODE)])]
    with pytest.raises(ValueError, match="Exercise name is ambiguous"):
        exercise_sessions(workouts, "bench press", catalog=files.exercise_catalog(), start=DAY, end=DAY)


def test_cli_displays_known_volume_without_guessing_missing_weights(run_cli, tmp_path, monkeypatch):
    class Today(date):
        @classmethod
        def today(cls):
            return DAY

    monkeypatch.setattr("garmin_train.cli.handlers.date", Today)
    rec = workout(1, DAY.isoformat(), [
        ("Жим лёжа", 8, 60, CODE),
        ("Жим лёжа", 7, None, CODE),
        ("Bench press", 10, 30, OTHER_CODE),
    ]) | {"program": "Грудь"}
    files.save_workout(tmp_path, 1, rec)
    files.save_workout(tmp_path, 2, workout(2, "2026-12-01", [("Жим лёжа", 10, 70, CODE)]))

    code, out, err = run_cli("--lang", "ru", "progress", "/".join(CODE), "--days", 1)

    assert code == 0, err
    assert "2026-12-02 | 60 kg × 8 | 480 (неполный)" in out
    assert "2026-12-01" not in out


def test_generic_bench_code_keeps_distinct_press_variants_separate():
    general = ("BENCH_PRESS", None)
    workouts = [workout(1, "2026-12-02", [
        ("Bench Press", 10, 70, general),
        ("Жим лёжа", 8, 60, general),
        ("Жим на наклонной", 8, 40, general),
        ("Жим в Хаммере", 10, 50, general),
    ])]

    sessions = exercise_sessions(workouts, "Жим лёжа", catalog=files.exercise_catalog(), start=DAY, end=DAY, code=general)

    assert exercise_progress(sessions) == [DayProgress(DAY, (60, 8), 480, False)]


def test_literal_category_code_finds_a_reviewed_label_but_does_not_merge_variants():
    general = ("BENCH_PRESS", None)
    workouts = [workout(1, "2026-12-02", [("Жим лёжа", 8, 60, general)])]
    sessions = exercise_sessions(workouts, "BENCH_PRESS", catalog=files.exercise_catalog(), start=DAY, end=DAY, code=general)
    assert exercise_progress(sessions) == [DayProgress(DAY, (60, 8), 480, False)]

    workouts.append(workout(2, "2026-12-02", [("Жим на наклонной", 10, 40, general)]))
    with pytest.raises(ValueError, match="several recorded names"):
        exercise_sessions(workouts, "BENCH_PRESS", catalog=files.exercise_catalog(), start=DAY, end=DAY, code=general)


def test_exact_name_finds_an_imported_code_without_set_identity():
    code = ("SQUAT", "GOBLET_SQUAT")
    raw = workout(1, "2026-12-02", [("SQUAT/GOBLET_SQUAT", 8, 24, None)])
    sessions = exercise_sessions([raw], "Goblet Squat", catalog=files.exercise_catalog(), start=DAY, end=DAY, code=code)
    assert exercise_progress(sessions) == [DayProgress(DAY, (24, 8), 192, False)]


def test_legacy_custom_label_does_not_prove_the_retained_code():
    code = ("SQUAT", "BARBELL_BACK_SQUAT")
    legacy = workout(1, "2026-12-02", [("Machine squat", 8, 150, code)])
    del legacy["note_only"]

    assert not exercise_sessions([legacy], "SQUAT/BARBELL_BACK_SQUAT", catalog=files.exercise_catalog(), start=DAY, end=DAY, code=code)
    assert not exercise_sessions([legacy], "Barbell Back Squat", catalog=files.exercise_catalog(), start=DAY, end=DAY, code=code)
    sessions = exercise_sessions([legacy], "Machine squat", catalog=files.exercise_catalog(), start=DAY, end=DAY)
    assert exercise_progress(sessions) == [DayProgress(DAY, (150, 8), 1200, False)]
