from collections.abc import Sequence

from garmin_train.domain.activity import SetLabelKey
from garmin_train.domain.catalog import Catalog
from garmin_train.domain.matching import align, choose
from garmin_train.domain.programs import Exercise
from garmin_train.domain.workout import WorkoutLog

BARBELL = ("BENCH_PRESS", "BARBELL_BENCH_PRESS")
DUMBBELL = ("BENCH_PRESS", "DUMBBELL_BENCH_PRESS")
CATALOG: Catalog = {
    "/".join(BARBELL): {
        "name_ru": "Жим штанги лёжа",
        "garmin_en": "Barbell Bench Press",
        "garmin_ru": "Жим штанги лежа",
        "aliases": "Press|Flat bench",
    },
    "/".join(DUMBBELL): {
        "name_ru": "Жим гантелей лёжа",
        "garmin_en": "Dumbbell Bench Press",
        "garmin_ru": "Жим гантелей лежа",
        "aliases": "Press|Dumbbell bench",
    },
}
SQUAT = Exercise("Squat", 2, None)
BENCH = Exercise("Barbell Bench Press", 1, BARBELL)
ROW = Exercise("Row", 1, None)
PLAN = (SQUAT, BENCH, ROW)


def workout(
    *labels: str,
    keys: Sequence[SetLabelKey | None] = (),
    note_only: Sequence[int] | None = (),
) -> WorkoutLog:
    log: WorkoutLog = {
        "activity_id": 42,
        "date": "2026-12-02",
        "program": "Watch title",
        "sets": [[i, label, 8, 30, 20] for i, label in enumerate(labels, 1)],
    }
    if keys:
        log["label_keys"] = list(keys)
    if note_only is not None:
        log["note_only"] = list(note_only)
    return log


def test_reordered_exercises_keep_every_match_and_reduce_similarity() -> None:
    ordered = align(workout("Squat", "Squat", "Flat bench", "Row"), PLAN, CATALOG)
    reordered = align(workout("Row", "Squat", "Squat", "Flat bench"), PLAN, CATALOG)

    assert ordered.assignments == (0, 0, 1, 2)
    assert not ordered.reordered
    assert reordered.assignments == (2, 0, 0, 1)
    assert reordered.reordered
    assert 0 < reordered.score < ordered.score <= 1


def test_skipped_exercise_does_not_shift_later_assignments() -> None:
    log = workout("Squat", "Squat", "Row")
    result = align(log, PLAN, CATALOG)

    assert result.assignments == (0, 0, 2)
    assert not result.reordered
    assert not result.suggestions
    assert 0 < result.score < align(log, (SQUAT, ROW), CATALOG).score


def test_extra_known_sets_stay_assigned_but_unknown_sets_do_not() -> None:
    log = workout("Squat", "Squat", "Squat", "Flat bench", "Row", "UNKNOWN")
    result = align(log, PLAN, CATALOG)
    exact = align(workout("Squat", "Squat", "Flat bench", "Row"), PLAN, CATALOG)

    assert result.assignments == (0, 0, 0, 1, 2, None)
    assert not result.suggestions
    assert 0 < result.score < exact.score


def test_similarity_prefers_the_right_counts_with_the_same_exercises() -> None:
    log = workout("Squat", "Squat", "Flat bench", "Row")
    longer = (Exercise("Squat", 4, None), BENCH, ROW)

    assert align(log, longer, CATALOG).score < align(log, PLAN, CATALOG).score
    assert choose(log, {"Watch title": longer, "Plan A": PLAN}, CATALOG) == "Plan A"


def test_replacement_in_the_planned_slot_is_suggested_but_not_matched() -> None:
    log = workout("Squat", "Squat", "Dumbbell bench", "Row")
    result = align(log, PLAN, CATALOG)

    assert result.assignments == (0, 0, None, 2)
    assert result.suggestions == {2: 1}
    assert result.score < align(workout("Squat", "Squat", "Flat bench", "Row"), PLAN, CATALOG).score


def test_exact_codes_disambiguate_identical_labels_and_catalog_aliases_match() -> None:
    exercises = (Exercise("Press", 1, BARBELL), Exercise("Press", 1, DUMBBELL))
    log = workout("Press", "FLAT__BENCH", keys=((1, None, *DUMBBELL), None))

    assert align(log, exercises, CATALOG).assignments == (1, 0)
    assert align(workout("Press"), exercises, CATALOG).assignments == (None,)
    assert align(workout("/".join(BARBELL)), exercises, CATALOG).assignments == (0,)


def test_note_only_label_matches_by_normalized_name_not_original_code() -> None:
    exercises = (BENCH, Exercise("Жим в тренажёре", 1, None))
    log = workout("Flat bench", "ЖИМ-в тренажере", keys=(None, (2, None, *BARBELL)), note_only=(2,))

    assert align(log, exercises, CATALOG).assignments == (0, 1)


def test_legacy_custom_label_does_not_prove_the_retained_code() -> None:
    log = workout("Machine press", keys=((1, None, *BARBELL),), note_only=None)

    assert align(log, (BENCH,), CATALOG).assignments == (None,)


def test_choose_uses_exercises_instead_of_title_and_accepts_reordered_sets() -> None:
    log = workout("Row", "Flat bench", "Squat", "Squat")
    candidates = {"Watch title": (ROW, Exercise("Deadlift", 3, None)), "Plan A": PLAN}

    assert choose(log, candidates, CATALOG) == "Plan A"


def test_choose_refuses_ambiguous_programs_even_when_one_matches_the_title() -> None:
    log = workout("Squat", "Squat", "Flat bench", "Row")

    assert choose(log, {"Watch title": PLAN, "Plan A": PLAN}, CATALOG) is None


def test_choose_refuses_a_near_tie_even_with_one_exact_match() -> None:
    log = workout(*(["Squat"] * 10))
    exact = (Exercise("Squat", 10, None),)
    similar = (Exercise("Squat", 11, None),)

    assert choose(log, {"Watch title": exact, "Plan A": similar}, CATALOG) is None


def test_choose_refuses_weak_evidence_even_when_the_title_matches() -> None:
    assert choose(workout("Squat", "UNKNOWN", "Shrug", "Curl"), {"Watch title": PLAN}, CATALOG) is None
    assert choose(workout("UNKNOWN"), {"Plan A": PLAN}, CATALOG) is None


def test_choose_refuses_warmup_only_evidence() -> None:
    warmup = Exercise("Разминка", 3, ("WARM_UP", None))
    log = workout("Разминка", "Разминка", "Разминка")

    assert choose(log, {"Warm-up": (warmup,), "Plan A": (warmup, *PLAN)}, CATALOG) is None
