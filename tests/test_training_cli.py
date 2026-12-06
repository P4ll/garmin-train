from datetime import date, timedelta
from unittest.mock import patch

import pytest

from garmin_train import plan
from garmin_train.repositories import files


def next_monday():
    today = date.today()
    return today + timedelta(days=7 - today.weekday())


def test_calendar_uses_configured_days_then_respects_explicit_week_dates(run_cli, monkeypatch, tmp_path):
    monkeypatch.setenv("GARMIN_TRAIN_HOME", str(tmp_path))
    config = tmp_path / "plan.toml"
    config.write_text('weekdays = ["tue", "thu"]\nprograms = ["back", "legs"]\n', encoding="utf-8")
    monday = next_monday()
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


@pytest.mark.parametrize("position", ["before", "after", "both"])
def test_plan_set_honors_week_in_either_option_position(run_cli, monkeypatch, tmp_path, position):
    monkeypatch.setenv("GARMIN_TRAIN_HOME", str(tmp_path))
    week = next_monday() + timedelta(days=14)
    args = {
        "before": ("--week", week, "set"),
        "after": ("set", "--week", week),
        "both": ("--week", week, "set", "--week", week + timedelta(days=1)),
    }[position]

    code, out, err = run_cli("plan", *args)

    assert code == 0, err
    assert out.splitlines()[0] == f"{week} | back | planned"
    assert not plan.week(tmp_path, plan.week_start(date.today()))


def test_plan_set_rejects_conflicting_weeks_without_saving(run_cli, monkeypatch, tmp_path):
    monkeypatch.setenv("GARMIN_TRAIN_HOME", str(tmp_path))
    week = next_monday()
    following = week + timedelta(days=7)

    code, _, err = run_cli("plan", "--week", week, "set", "--week", following)

    assert code == 1
    assert "select different weeks" in err
    assert not plan.week(tmp_path, week)
    assert not plan.week(tmp_path, following)


def test_link_off_day_records_fact_without_shifting_remaining_plans(run_cli, monkeypatch, tmp_path):
    monkeypatch.setenv("GARMIN_TRAIN_HOME", str(tmp_path))
    monday = next_monday() - timedelta(days=14)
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


def test_chatgpt_explanation_is_opt_in_and_does_not_receive_activity_records(run_cli, monkeypatch, tmp_path):
    monkeypatch.setenv("GARMIN_TRAIN_HOME", str(tmp_path))
    program = tmp_path / "push.txt"
    program.write_text("# Push\nBench press — 3 sets\n", encoding="utf-8")
    files.save_workout(tmp_path, 987654321, {"date": date.today().isoformat(), "activity_id": 987654321,
                                            "program": "Private activity title", "sets": [[1, "Bench press", 8, 50, 20]]})
    with patch("garmin_train.chatgpt.explain_plan", return_value="Reason only") as explain:
        code, local, err = run_cli("coach", "--program", program)
        assert code == 0, err
        assert "Bench press | sets: 3" in local
        assert not explain.called

        code, out, err = run_cli("coach", "--program", program, "--explain")
        assert code == 0, err
        assert "Reason only" in out and "Bench press | sets: 3" in out
        _, summary = explain.call_args.args
        assert "Bench press | sets: 3" in summary
        assert "987654321" not in summary and "Private activity title" not in summary


def test_explicit_program_coach_applies_available_step_to_two_matching_sessions(run_cli, monkeypatch, tmp_path):
    monkeypatch.setenv("GARMIN_TRAIN_HOME", str(tmp_path))
    program = tmp_path / "push.txt"
    program.write_text("# Push\nBench press — 3 [garmin=BENCH_PRESS/BARBELL_BENCH_PRESS]\n", encoding="utf-8")
    for activity in (1, 2):
        files.save_workout(tmp_path, activity, {
            "date": (date.today() - timedelta(days=activity)).isoformat(),
            "activity_id": activity,
            "program": "Push",
            "sets": [[number, "Bench press", 12, 60, None] for number in range(1, 4)],
            "label_keys": [[number, None, "BENCH_PRESS", "BARBELL_BENCH_PRESS"] for number in range(1, 4)],
        })

    code, out, err = run_cli("coach", "--program", program, "--step-kg", "1=2.5")

    assert code == 0, err
    assert "Bench press | sets: 3 | reps: 8–12 | weight: 62.5 kg" in out


def test_default_calendar_proposes_next_week_after_all_configured_days_pass(run_cli, monkeypatch, tmp_path):
    class Sunday(date):
        @classmethod
        def today(cls):
            return date(2026, 12, 6)

    monkeypatch.setenv("GARMIN_TRAIN_HOME", str(tmp_path))
    monkeypatch.setattr("garmin_train.training_cli.date", Sunday)
    (tmp_path / "plan.toml").write_text('weekdays = ["tue"]\nprograms = ["back"]\n', encoding="utf-8")

    code, proposed, err = run_cli("plan")
    assert code == 0, err
    assert "2026-12-08 | back | proposed" in proposed
    code, confirmed, err = run_cli("plan", "set")
    assert code == 0, err
    assert confirmed.splitlines() == ["2026-12-08 | back | planned"]
