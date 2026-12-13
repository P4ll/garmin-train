from datetime import date, timedelta
from unittest.mock import patch

import pytest

from garmin_train.domain.plan import Slot
from garmin_train.repositories import files
from garmin_train.repositories.calendar import Calendar

TODAY = date(2026, 12, 6)
NEXT_MONDAY = date(2026, 12, 7)


@pytest.fixture(autouse=True)
def sunday():
    with patch("garmin_train.cli.training.date", wraps=date) as clock:
        clock.today.return_value = TODAY
        yield


def test_calendar_uses_configured_days_then_respects_explicit_week_dates(run_cli, tmp_path):
    config = tmp_path / "plan.toml"
    config.write_text('weekdays = ["tue", "thu"]\nprograms = ["back", "legs"]\n', encoding="utf-8")
    monday = NEXT_MONDAY
    tuesday = monday + timedelta(days=1)
    thursday = monday + timedelta(days=3)
    saturday = monday + timedelta(days=5)

    code, preview, err = run_cli("plan", "--week", monday)
    assert code == 0, err
    assert f"{tuesday} | back | proposed" in preview
    assert f"{thursday} | legs | proposed" in preview

    code, _, err = run_cli("plan", "set", f"{saturday}=legs")
    assert code == 0, err
    config.write_text('weekdays = ["wed"]\nprograms = ["back"]\n', encoding="utf-8")
    code, saved, err = run_cli("plan", "--week", monday)
    assert code == 0, err
    assert saved.splitlines() == [f"{saturday} | legs | planned"]

    code, workout, err = run_cli("coach")
    assert code == 0, err
    assert f"Planned workout: {saturday}" in workout
    assert "Приседания в гакк-тренажёре | sets: 4" in workout


@pytest.mark.parametrize("args", [
    pytest.param(("--week", "2026-12-21", "set"), id="before"),
    pytest.param(("set", "--week", "2026-12-21"), id="after"),
    pytest.param(("--week", "2026-12-21", "set", "--week", "2026-12-22"), id="both"),
])
def test_plan_set_honors_week_in_either_option_position(run_cli, tmp_path, args):
    code, out, err = run_cli("plan", *args)

    assert code == 0, err
    assert out.splitlines()[0] == "2026-12-21 | back | planned"
    calendar = Calendar(tmp_path)
    assert calendar.week(date(2026, 12, 21))[0] == Slot(date(2026, 12, 21), "back")
    assert not calendar.week(date(2026, 11, 30))
    assert not calendar.week(NEXT_MONDAY)


def test_plan_set_rejects_conflicting_weeks_without_saving(run_cli, tmp_path):
    week = NEXT_MONDAY
    following = week + timedelta(days=7)

    code, _, err = run_cli("plan", "--week", week, "set", "--week", following)

    assert code == 1
    assert "select different weeks" in err
    calendar = Calendar(tmp_path)
    assert not calendar.week(week)
    assert not calendar.week(following)


def test_link_off_day_records_fact_without_shifting_remaining_plans(run_cli, tmp_path):
    monday = date(2026, 11, 23)
    wednesday = monday + timedelta(days=2)
    thursday = monday + timedelta(days=3)
    friday = monday + timedelta(days=4)
    files.save_workout(tmp_path, 44, {"date": thursday.isoformat(), "activity_id": 44, "program": "Ноги",
                                     "sets": [[1, "Leg Press", 8, 50, 20]]})
    code, _, err = run_cli("plan", "set", f"{wednesday}=legs", f"{friday}=back")
    assert code == 0, err
    code, _, err = run_cli("plan", "link", wednesday, 44)
    assert code == 0, err

    code, out, err = run_cli("plan", "--week", monday)
    assert code == 0, err
    assert out.splitlines() == [f"{wednesday} | legs | completed (Garmin 44)", f"{friday} | back | missed"]


def test_chatgpt_explanation_is_opt_in_and_does_not_receive_activity_records(run_cli, tmp_path):
    program = tmp_path / "push.txt"
    program.write_text("# Push\nBench press — 3 sets\n", encoding="utf-8")
    files.save_workout(tmp_path, 987654321, {"date": TODAY.isoformat(), "activity_id": 987654321,
                                            "program": "Private activity title", "sets": [[1, "Bench press", 8, 50, 20]]})
    with patch("garmin_train.repositories.chatgpt.explain_plan", return_value="Reason only") as explain:
        code, local, err = run_cli("coach", "--program", program)
        assert code == 0, err
        assert "Bench press | sets: 3" in local
        assert not explain.called

        code, out, err = run_cli("coach", "--program", program, "--explain")
        assert code == 0, err
        assert "Reason only" in out and "Bench press | sets: 3" in out
        explain.assert_called_once()
        _, summary = explain.call_args.args
        assert "Bench press | sets: 3" in summary
        assert "987654321" not in summary and "Private activity title" not in summary


def test_explicit_program_coach_applies_available_step_to_two_matching_sessions(run_cli, tmp_path):
    program = tmp_path / "push.txt"
    program.write_text("# Push\nBench press — 3 [garmin=BENCH_PRESS/BARBELL_BENCH_PRESS]\n", encoding="utf-8")
    for activity in (1, 2):
        files.save_workout(tmp_path, activity, {
            "date": (TODAY - timedelta(days=activity)).isoformat(),
            "activity_id": activity,
            "program": "Push",
            "sets": [[number, "Bench press", 12, 60, None] for number in range(1, 4)],
            "label_keys": [[number, None, "BENCH_PRESS", "BARBELL_BENCH_PRESS"] for number in range(1, 4)],
        })

    code, out, err = run_cli("coach", "--program", program, "--step-kg", "1=2.5")

    assert code == 0, err
    assert "Bench press | sets: 3 | reps: 8–12 | weight: 62.5 kg" in out


def test_default_calendar_proposes_next_week_after_all_configured_days_pass(run_cli, tmp_path):
    (tmp_path / "plan.toml").write_text('weekdays = ["tue"]\nprograms = ["back"]\n', encoding="utf-8")

    code, proposed, err = run_cli("plan")
    assert code == 0, err
    assert "2026-12-08 | back | proposed" in proposed
    code, confirmed, err = run_cli("plan", "set")
    assert code == 0, err
    assert confirmed.splitlines() == ["2026-12-08 | back | planned"]
