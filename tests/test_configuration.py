from datetime import date
from types import MappingProxyType

import pytest

from garmin_train.errors import StorageError
from garmin_train.models.coach import CoachPlan
from garmin_train.repository.filesystem import files, preferences
from garmin_train.repository.sqlite.cycle import load_plan, save_plan
from garmin_train.repository.sqlite.database import write_transaction
from garmin_train.services.planning.calendar import schedule_defaults


def test_partial_settings_round_trip_without_filling_defaults(tmp_path):
    assert preferences.preferences(tmp_path) == preferences.sync_status(tmp_path) == {}

    preferences.save_preferences(tmp_path, {"pounds": False})
    preferences.save_sync_status(tmp_path, {"attempt": 42, "period": "this week"})

    assert preferences.preferences(tmp_path) == {"pounds": False}
    assert preferences.sync_status(tmp_path) == {"attempt": 42, "period": "this week"}
    preferences.clear_sync_status(tmp_path)
    assert preferences.sync_status(tmp_path) == {}


def test_aliases_and_weight_steps_keep_other_entries(tmp_path, journal):
    assert files.read_aliases(tmp_path) == journal.weight_steps("push") == {}
    files.save_aliases(tmp_path, {"присед": "SQUAT"})
    files.save_aliases(tmp_path, {"жим": "BENCH_PRESS"})
    journal.save_weight_steps("push", {"Жим": 2.5})
    journal.save_weight_steps("pull", {"Row": 5})
    journal.save_weight_steps("push", {"Жим": 1.25})

    assert files.read_aliases(tmp_path) == {"присед": "SQUAT", "жим": "BENCH_PRESS"}
    assert journal.weight_steps("push") == {"Жим": 1.25}
    assert journal.weight_steps("pull") == {"Row": 5}
    assert journal.weight_steps("legs") == {}


@pytest.mark.parametrize(("name", "raw"), [
    ("preferences.json", b'{"pounds": "false"}'),
    ("preferences.json", b'{"theme": "private-marker"}'),
    ("preferences.json", b'{"private-marker": true}'),
    ("preferences.json", b'{"auto": null}'),
    ("sync-status.json", b'[]'),
    ("sync-status.json", b'{"attempt": "42"}'),
    ("sync-status.json", b'{"attempt": NaN}'),
    ("sync-status.json", b'{"error": {"private-marker": true}}'),
    ("aliases.json", b'{"squat": ["private-marker"]}'),
    ("aliases.json", b'{"private-marker": "\xff"}'),
    ("coach-steps.json", b'{"push": {"Bench": true}}'),
    ("coach-steps.json", b'{"push": {"Bench": 0}}'),
    ("coach-steps.json", b'{"push": {"Bench": Infinity}}'),
    ("coach-steps.json", b'{"push": {"Bench": "2.5"}}'),
    ("coach-steps.json", b'{"push": ["private-marker"]}'),
])
def test_invalid_json_settings_raise_safe_storage_errors(tmp_path, journal, name, raw):
    (tmp_path / name).write_bytes(raw)
    read = {
        "preferences.json": lambda: preferences.preferences(tmp_path),
        "sync-status.json": lambda: preferences.sync_status(tmp_path),
        "aliases.json": lambda: files.read_aliases(tmp_path),
        "coach-steps.json": lambda: journal.weight_steps("push"),
    }[name]

    with pytest.raises(StorageError) as failure:
        read()

    assert "private-marker" not in str(failure.value)
    assert str(tmp_path) not in str(failure.value)


def test_invalid_settings_cannot_replace_saved_data(tmp_path, journal):
    preferences.save_preferences(tmp_path, {"theme": "dark"})
    with pytest.raises(StorageError):
        preferences.save_preferences(tmp_path, {"theme": "unlisted"})
    assert preferences.preferences(tmp_path) == {"theme": "dark"}

    journal.save_weight_steps("push", {"Bench": 2.5})
    with pytest.raises(StorageError):
        journal.save_weight_steps("push", {"Bench": -1})
    assert journal.weight_steps("push") == {"Bench": 2.5}

    path = tmp_path / "aliases.json"
    path.write_text('{"old": null}', encoding="utf-8")
    with pytest.raises(StorageError):
        files.save_aliases(tmp_path, {"new": "SQUAT"})
    assert path.read_text(encoding="utf-8") == '{"old": null}'


def test_schedule_defaults_accept_mappings_without_reordering_programs():
    assert schedule_defaults(MappingProxyType({"weekdays": ["fri", "tue"]})) == (
        [1, 4], ["back", "legs2", "chest-arm", "legs"],
    )
    assert schedule_defaults({"programs": ["legs", "back"]}) == ([0, 2, 4], ["legs", "back"])


@pytest.mark.parametrize(("config", "message"), [
    ('cycle = "private-marker"', "Unknown plan.toml fields: cycle."),
    ('weekdays = ["mon", "mon"]', "weekdays must be a non-empty list of unique days"),
    ('weekdays = [{ value = "private-marker" }]', "weekdays must be a non-empty list of unique days"),
    ('programs = "private-marker"', "programs must be a non-empty list of program references"),
    ('programs = [{ value = "private-marker" }]', "must be a saved name or a .txt/.toml path"),
    ('programs = ["private-marker"', "Check the values you entered."),
])
@pytest.mark.usefixtures("no_garmin")
def test_invalid_plan_toml_keeps_safe_cli_diagnostics(run_cli, tmp_path, config, message):
    (tmp_path / "plan.toml").write_text(config, encoding="utf-8")

    code, out, err = run_cli("plan", "--week", "2026-12-21")

    assert code == 1 and not out
    assert message in err
    assert "private-marker" not in err
    assert str(tmp_path) not in err


@pytest.mark.parametrize(("goals", "start", "deload"), [
    ('{"private-marker":', None, None),
    ('{"private-marker": [80]}', None, None),
    ('{"private-marker": ["80", 10]}', None, None),
    ('{"private-marker": [80, 10.0]}', None, None),
    ('{"private-marker": [80, true]}', None, None),
    ('{"private-marker": [80, 0]}', None, None),
    ('{"private-marker": [Infinity, 10]}', None, None),
    ('{}', "private-marker", None),
    ('{}', None, "2026-02-30"),
])
def test_invalid_stored_cycle_settings_raise_safe_storage_errors(tmp_path, goals, start, deload):
    with write_transaction(tmp_path) as db:
        db.execute("insert into coach_plans values (?, ?, ?, ?)", ("push", goals, start, deload))

    with pytest.raises(StorageError) as failure:
        load_plan(tmp_path, "push")

    assert "private-marker" not in str(failure.value)
    assert str(tmp_path) not in str(failure.value)


def test_invalid_goal_does_not_replace_existing_cycle(tmp_path):
    before = CoachPlan({"Bench": (80, 10)}, date(2026, 12, 21))
    save_plan(tmp_path, "push", before)
    with pytest.raises(StorageError):
        save_plan(tmp_path, "push", CoachPlan({"Bench": (0, 10)}))
    assert load_plan(tmp_path, "push") == before
