from collections.abc import Sequence
from datetime import date, timedelta
from math import inf, nan

import pytest

from garmin_train.models.exercise import Exercise
from garmin_train.models.progress import ExerciseSession
from garmin_train.models.workout import WorkoutLog
from garmin_train.repository.filesystem.files import exercise_catalog
from garmin_train.services.training.trends import trend, volume

TODAY = date(2026, 12, 14)
BENCH = Exercise("Bench Press", 2, ("BENCH_PRESS", "BARBELL_BENCH_PRESS"))
OTHER_BENCH = Exercise(BENCH.name, 2, ("BENCH_PRESS", "DUMBBELL_BENCH_PRESS"))
FLAT = ((8, 50), (7, 50))
type Measurement = tuple[int | None, float | None]


def workout(
    age: int, *measurements: Measurement, exercise: Exercise = BENCH, activity_id: int | None = None
) -> WorkoutLog:
    return {
        "date": (TODAY - timedelta(days=age)).isoformat(),
        "activity_id": 100 - age if activity_id is None else activity_id,
        "sets": [
            [number, exercise.name, reps, weight, None] for number, (reps, weight) in enumerate(measurements, 1)
        ],
        "label_keys": [
            [number, None, *exercise.code] if exercise.code else None for number in range(1, len(measurements) + 1)
        ],
        "note_only": [],
    }


@pytest.mark.parametrize(("latest", "record"), [
    pytest.param((7, 60), False, id="older-heavier-set-wins"),
    pytest.param((7, 65), False, id="tie-does-not-count"),
    pytest.param((8, 65), True, id="same-load-more-reps"),
    pytest.param((5, 70), True, id="heavier-even-with-fewer-reps"),
])
def test_record_must_beat_every_earlier_best(latest: Measurement, record: bool) -> None:
    previous = workout(2, *FLAT)
    log = workout(0, latest)
    result = trend(log, [previous, log, workout(8, (7, 65)), workout(-1, (20, 200))], BENCH, exercise_catalog())

    assert result.previous == ExerciseSession(TODAY - timedelta(days=2), FLAT)
    assert result.record is record


def test_same_day_logs_are_not_prior_data() -> None:
    log = workout(0, (9, 55))
    history = [workout(2, *FLAT), workout(0, *FLAT, activity_id=99), log]
    result = trend(log, history, BENCH, exercise_catalog())

    assert result.previous is None
    assert not result.record
    assert not result.plateau


def test_duplicate_prior_day_cannot_pad_plateau_or_hide_a_heavier_set() -> None:
    history = [workout(3, *FLAT), workout(2, *FLAT), workout(2, *FLAT, activity_id=96)]
    result = trend(workout(0, *FLAT), history, BENCH, exercise_catalog())
    assert result.previous is None
    assert not result.plateau

    earlier = [workout(2, (8, 65)), workout(2, *FLAT, activity_id=101)]
    assert not trend(workout(0, (8, 60)), earlier, BENCH, exercise_catalog()).record


def test_ambiguous_name_does_not_merge_different_codes() -> None:
    history = [workout(2, *FLAT), workout(4, (10, 70), exercise=OTHER_BENCH)]
    log = workout(0, (8, 60))
    ambiguous = trend(log, history, Exercise(BENCH.name, 2, None), exercise_catalog())
    identified = trend(log, history, BENCH, exercise_catalog())

    assert ambiguous.previous is None
    assert not ambiguous.record
    assert not ambiguous.plateau
    assert identified.record


@pytest.mark.parametrize(("last", "plateau"), [
    pytest.param(FLAT, True, id="four-comparable-flat-sessions"),
    pytest.param(((8, 50), (8, 50)), False, id="total-reps-improved-with-same-best-set"),
    pytest.param(((8, 50), (7, 45)), False, id="mixed-load"),
    pytest.param(((8, 50),), False, id="set-count-changed"),
    pytest.param(((8, 50), (None, 50)), False, id="missing-reps"),
    pytest.param(((8, 50), (7, None)), False, id="missing-load"),
])
def test_plateau_requires_comparable_complete_sessions(last: Sequence[Measurement], plateau: bool) -> None:
    history = [workout(age, *FLAT) for age in (2, 4, 6)]
    result = trend(workout(0, *last), history, BENCH, exercise_catalog())

    assert result.plateau is plateau


def test_plateau_looks_for_progress_throughout_the_window() -> None:
    history = [workout(2, *FLAT), workout(4, (8, 50), (8, 50)), workout(6, *FLAT)]
    assert not trend(workout(0, *FLAT), history, BENCH, exercise_catalog()).plateau


def test_record_requires_measured_prior_data() -> None:
    history = [workout(2, (None, 55), (8, None))]
    result = trend(workout(0, (8, 60)), history, BENCH, exercise_catalog())
    assert result.previous == ExerciseSession(TODAY - timedelta(days=2), ((None, 55), (8, None)))
    assert not result.record


@pytest.mark.parametrize("warmup", [
    Exercise("Arm Circles", 2, ("WARM_UP", "ARM_CIRCLES")),
    Exercise("Разминка", 2, None),
])
def test_warmups_never_get_record_or_plateau_flags(warmup: Exercise) -> None:
    history = [workout(age, *FLAT, exercise=warmup) for age in (2, 4, 6)]
    catalog = exercise_catalog()
    assert not trend(workout(0, (8, 60), exercise=warmup), history, warmup, catalog).record
    assert not trend(workout(0, *FLAT, exercise=warmup), history, warmup, catalog).plateau


@pytest.mark.parametrize(("measurements", "expected"), [
    pytest.param(((8, 50), (7, 25), (6, 0)), (575, False), id="all-known"),
    pytest.param(((8, 50), (6, None), (None, 25)), (400, True), id="some-metrics-missing"),
    pytest.param(((6, None), (None, 25)), (None, True), id="no-measured-sets"),
    pytest.param(((6, 0),), (0, False), id="known-zero"),
    pytest.param(((6, 0), (None, 25)), (0, True), id="known-zero-with-missing-metrics"),
    pytest.param(((8, 50), (0, 25), (4, -10), (4, inf), (4, nan)), (400, True), id="invalid-metrics"),
    pytest.param((), (None, False), id="no-sets"),
])
def test_volume_counts_only_measured_sets(
    measurements: Sequence[Measurement], expected: tuple[float | None, bool]
) -> None:
    assert volume(workout(0, *measurements)) == expected
