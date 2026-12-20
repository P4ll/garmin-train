from datetime import date, timedelta

import pytest

from garmin_train.models.exercise import Exercise
from garmin_train.repository.filesystem import files
from garmin_train.services.training.coach import recommend, set_targets

TODAY = date(2026, 12, 6)
BENCH = Exercise("Bench Press", 3, ("BENCH_PRESS", None))
TOP = [(12, 50)] * 3


def prescribe(workouts, exercises, **options):
    return recommend(workouts, exercises, catalog=files.exercise_catalog(), today=TODAY, **options)


@pytest.fixture
def workouts():
    return []


def record(workouts, activity, age, exercise, measurements):
    workouts.append({
        "date": (TODAY - timedelta(days=age)).isoformat(),
        "activity_id": activity,
        "sets": [[index, exercise.name, reps, weight, None]
                 for index, (reps, weight) in enumerate(measurements, 1)],
        "label_keys": [[index, None, *exercise.code] if exercise.code else None
                       for index in range(1, len(measurements) + 1)],
    })


def test_repeated_success_uses_only_supplied_step_for_correct_exercise(workouts):
    incline = Exercise("Incline Bench Press", 2, BENCH.code)
    for number, age in enumerate((2, 9), 1):
        record(workouts, number * 2, age, BENCH, TOP)
        record(workouts, number * 2 + 1, age, incline, [(13, 30), (12, 30)])

    first, second = prescribe(workouts, [incline, BENCH], steps={2: 2.5})

    assert (first.name, first.sets, first.rep_range, first.weight_kg) == (incline.name, 2, (8, 12), 30)
    assert "without a known increment" in first.reason
    assert (second.name, second.sets, second.rep_range, second.weight_kg) == (BENCH.name, 3, (8, 12), 52.5)


@pytest.mark.parametrize(("prior", "prior_age", "latest", "weight"), [
    pytest.param(None, 0, TOP, 50, id="only-one-session"),
    pytest.param(TOP, 30, TOP, 50, id="stale-session"),
    pytest.param(TOP, -1, TOP, 50, id="future-session"),
    pytest.param(TOP, 2, TOP, None, id="same-day"),
    pytest.param([(12, 49)] * 3, 9, TOP, None, id="different-loads"),
    pytest.param([(12, 50), (12, 50), (11, 50)], 9, TOP, 50, id="prior-below-target"),
    pytest.param([(12, 50), (None, 50), (12, 50)], 9, TOP, 50, id="prior-missing-reps"),
    pytest.param(TOP, 9, [(12, 50), (12, None), (12, 50)], None, id="latest-missing-weight"),
    pytest.param(TOP, 9, [(12, 50), (None, 50), (12, 50)], None, id="latest-missing-reps"),
    pytest.param(TOP, 9, [(12, 50)] * 2, None, id="too-few-sets"),
    pytest.param(TOP, 9, [(12, 50)] * 4, None, id="too-many-sets"),
])
def test_no_increase_without_two_comparable_recent_sessions(workouts, prior, prior_age, latest, weight):
    if prior is not None:
        record(workouts, 1, prior_age, BENCH, prior)
    record(workouts, 2, 2, BENCH, latest)

    prescription, = prescribe(workouts, [BENCH], steps={1: 2.5})

    assert prescription.weight_kg == weight
    assert set_targets(BENCH, prescription) == [(None, weight)] * 3


def test_mixed_loads_increase_only_the_matching_sets(workouts):
    record(workouts, 1, 9, BENCH, TOP)
    record(workouts, 2, 2, BENCH, [(12, 50), (12, 49), (12, 50)])

    prescription, = prescribe(workouts, [BENCH], steps={1: 2.5})

    assert prescription.weight_kg is None
    assert set_targets(BENCH, prescription) == [(None, 52.5), (None, 49), (None, 52.5)]


def test_repeated_low_reps_and_exercise_specific_gap_have_no_invented_reduction(workouts):
    row = Exercise("Cable Row", 2, None)
    record(workouts, 1, 31, row, [(12, 40)] * 2)
    record(workouts, 2, 9, BENCH, [(7, 50), (8, 50), (8, 50)])
    record(workouts, 3, 2, BENCH, [(8, 50), (7, 50), (8, 50)])

    bench, cable_row = prescribe(workouts, [BENCH, row], steps={1: 2.5, 2: 5})

    assert bench.weight_kg is None and "lighter load" in bench.reason
    assert cable_row.weight_kg is None and "long break from this exercise" in cable_row.reason


def test_warmups_and_no_history_preserve_program_without_guessing(workouts):
    warmups = [Exercise("Arm Circles", 1, ("WARM_UP", "ARM_CIRCLES")), Exercise("Разминка", 2, None)]
    for number, exercise in enumerate(warmups, 1):
        for age in (2, 9):
            record(workouts, number * 10 + age, age, exercise, [(15, 5)] * exercise.count)

    first, second, bench = prescribe(workouts, [*warmups, BENCH], rep_range=(10, 15),
                                     steps={1: 5, 2: 5, 3: 2.5})

    assert (first.name, first.sets, first.rep_range, first.weight_kg) == ("Arm Circles", 1, None, None)
    assert (second.name, second.sets, second.rep_range, second.weight_kg) == ("Разминка", 2, None, None)
    assert bench.rep_range == (10, 15) and bench.weight_kg is None and "comfortable load" in bench.reason


def test_different_recorded_codes_for_same_label_do_not_block_known_variant(workouts):
    flat = Exercise(BENCH.name, 3, ("BENCH_PRESS", "BARBELL_BENCH_PRESS"))
    dumbbell = Exercise(BENCH.name, 3, ("BENCH_PRESS", "DUMBBELL_BENCH_PRESS"))
    record(workouts, 1, 2, flat, TOP)
    record(workouts, 2, 9, flat, TOP)
    record(workouts, 3, 3, dumbbell, [(12, 30)] * 3)

    ambiguous, = prescribe(workouts, [Exercise(BENCH.name, 3, None)], steps={1: 2.5})
    assert ambiguous.weight_kg is None and "Confirm the recorded exercise" in ambiguous.reason

    identified, = prescribe(workouts, [flat], steps={1: 2.5})
    assert identified.weight_kg == 52.5

    renamed = Exercise("Barbell Chest Press", 3, flat.code)
    original, alias = prescribe(workouts, [flat, renamed], steps={1: 2.5})
    for item in (original, alias):
        assert item.weight_kg is None and not item.set_weights
        assert "Confirm the exercise" in item.reason


def test_an_exercise_without_a_fixed_set_count_is_rejected():
    with pytest.raises(ValueError, match="fixed set counts"):
        prescribe([], [Exercise(BENCH.name, None, BENCH.code)])
