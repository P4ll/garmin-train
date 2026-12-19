from datetime import date, timedelta
from json import loads

import pytest

from garmin_train.application.chat import chat_plan
from garmin_train.application.plan import save_week
from garmin_train.application.training import gym_workout
from garmin_train.domain.coach import recommend, set_targets
from garmin_train.domain.cycle import CoachPlan
from garmin_train.domain.plan import week_start
from garmin_train.domain.programs import Exercise
from garmin_train.repositories import files
from garmin_train.repositories.cycle import save_plan
from garmin_train.repositories.journal import Journal
from garmin_train.repositories.watch import watch_program

TODAY = date(2026, 12, 14)
LIFT = Exercise("Жим", 2, None)


def logged(age, reps=(12, 10), weights=(60, 55), today=TODAY):
    return {
        "activity_id": 100 + age,
        "date": str(today - timedelta(days=age)),
        "program": "Верх",
        "sets": [[i, LIFT.name, n, weight, 30] for i, (n, weight) in enumerate(zip(reps, weights), 1)],
    }


def advice(logs, **options):
    (result,) = recommend(
        logs, [LIFT], catalog=files.exercise_catalog(), today=TODAY, steps={1: 2.5}, **options
    )
    return result


def test_progression_uses_matching_set_positions_without_overriding_fixed_targets():
    rec = advice([logged(1), logged(8)])
    assert set_targets(LIFT, rec) == [(None, 62.5), (None, 55)]
    changed = advice([logged(1, (12, 12)), logged(8, (12, 12), (60, 52.5))])
    assert changed.set_weights == (62.5, 55)
    fixed = Exercise("Жим", 2, None, ({"weight": 40000, "repetitionCount": 9}, {"repetitionCount": 8}))
    assert set_targets(fixed, rec) == [(9, 40), (8, 55)]


@pytest.mark.parametrize("other", [
    pytest.param(logged(8, weights=(55, 60)), id="swapped-loads"),
    pytest.param(logged(30), id="stale"),
    pytest.param(logged(-1), id="future"),
])
def test_incomparable_session_cannot_raise_pyramid_loads(other):
    assert set_targets(LIFT, advice([logged(1), other])) == [(None, 60), (None, 55)]


def test_distinct_same_day_sessions_leave_pyramid_loads_unset():
    second = logged(1) | {"activity_id": 102}
    assert set_targets(LIFT, advice([logged(1), second])) == [(None, None), (None, None)]


def test_eight_session_window_can_hold_back_an_increase_and_does_not_force_deload():
    logs = [logged(age, (12, 12)) for age in range(1, 10)]
    hard = {(100 + age, 2): 1 for age in (3, 4, 5, 6)}
    rec = advice(logs, efforts=hard)
    assert "deload week" in rec.reason and rec.rep_range == (8, 12)
    assert set_targets(LIFT, rec) == [(None, None), (None, None)]
    del hard[103, 2]
    hard[109, 2] = 0
    assert advice(logs, efforts=hard).set_weights == (62.5, 57.5)


def test_effort_applies_to_rated_exercise_only_and_blocks_risky_increase():
    logs = [logged(1), logged(8)]
    logs[0]["sets"].append([3, "Тяга", 5, 100, 30])
    assert advice(logs, efforts={(101, 3): 0}).set_weights == (62.5, 55)
    assert advice(logs, efforts={(101, 1): 1}).set_weights == (60, 55)
    strained = advice(logs, efforts={(101, 1): 1, (108, 2): 0})
    assert "deload week" in strained.reason
    assert set_targets(LIFT, strained) == [(None, None), (None, None)]


def test_plateau_uses_four_comparable_pyramids_not_different_profiles():
    logs = [logged(age, (10, 10)) for age in [1, 7, 14, 21]]
    plateau = advice(logs)
    assert "one extra rep" in plateau.reason
    assert set_targets(LIFT, plateau) == [(None, 60), (None, 55)]
    logs[-1] = logged(21, (10, 10), weights=(55, 60))
    repeat = advice(logs)
    assert "Repeat the recorded load" in repeat.reason
    assert set_targets(LIFT, repeat) == [(None, 60), (None, 55)]


def test_goal_requires_both_weight_and_reps_on_the_same_set():
    plan = CoachPlan(goals={LIFT.name: (100, 5)})
    rec = advice([logged(1, (4, 6), (100, 90)), logged(-1, (6, 6), (110, 110))], plan=plan)
    assert rec.rep_range == (4, 5)
    assert "Goal: 100 kg × 5" in rec.reason and "90 kg" in rec.reason
    assert "Goal reached" in advice([logged(1, (5, 6), (100, 90))], plan=plan).reason


def test_cycle_uses_training_date_and_does_not_compound_recovery():
    logs = [logged(1), logged(8)]
    plan = CoachPlan(cycle_start=TODAY)
    strength = advice(logs, plan=plan, workout_day=TODAY + timedelta(days=14))
    assert strength.rep_range == (4, 6)
    recovery = advice(logs, plan=plan, workout_day=TODAY + timedelta(days=21))
    assert recovery.rep_range == (6, 8) and recovery.set_weights == (50, 45)
    manual = CoachPlan(deload_week=TODAY)
    assert advice(logs, plan=manual).set_weights == (50, 45)
    resumed = advice(
        [logged(1, (8, 8), (50, 45)), logged(8)], plan=CoachPlan(deload_week=TODAY - timedelta(days=7))
    )
    assert resumed.set_weights == (60, 55)


@pytest.mark.usefixtures("no_garmin")
def test_mixed_targets_are_shared_by_week_gym_watch_chat_review_and_cli(tmp_path, calendar, client, run_cli):
    day = date.today()
    program = tmp_path / "bench.txt"
    program.write_text("# Верх\nЖим — 2 подхода\n", encoding="utf-8")
    save_week(calendar, week_start(day), {day: str(program)})
    journal = Journal(tmp_path)
    journal.save_weight_steps(str(program), {LIFT.name: 2.5})
    save_plan(tmp_path, str(program), CoachPlan(goals={LIFT.name: (80, 12)}))
    for age in (1, 8):
        log = logged(age, today=day)
        journal.save(log["activity_id"], log)
    calendar.link(day, 101, day - timedelta(days=1))
    assert "62,5 / 55 кг" in client.get("/workouts/101").text
    (slot,) = calendar.week(week_start(day))
    calendar.unlink(day, 101, slot.version)
    week = client.get("/calendar").text
    assert "Цель: 80 кг × 12" in week and "62,5<br>55" in week
    for url in ("/gym", "/gym?offline=1"):
        text = client.get(url).text
        assert "Цель: 80 кг × 12" in text
        assert text.index("62,5 × 8–12") < text.index("55 × 8–12")
    title, blocks, _ = gym_workout(calendar, journal, day, day)
    steps = watch_program(title, blocks)["workoutSegments"][0]["workoutSteps"]
    assert [step["weightValue"] for step in steps] == [62500, 55000]
    assert "8–12" in steps[0]["description"]
    (planned,) = loads(chat_plan(calendar, journal, day))["next_workout"]["exercises"]
    assert planned["targets_reps_kg"] == [[None, 62.5], [None, 55]]
    code, out, err = run_cli("coach")
    assert code == 0, err
    assert "62.5 kg / 55 kg" in out and "Goal: 80 kg × 12" in out
