from datetime import date, timedelta

import pytest

from garmin_train import plan
from garmin_train.plan import Slot
from garmin_train.repositories import files

MONDAY = date(2026, 12, 7)
TUESDAY = MONDAY + timedelta(days=1)
WEDNESDAY = MONDAY + timedelta(days=2)
THURSDAY = MONDAY + timedelta(days=3)
FRIDAY = MONDAY + timedelta(days=4)
SATURDAY = MONDAY + timedelta(days=5)
SUNDAY = MONDAY + timedelta(days=6)
NEXT_WEEK = MONDAY + timedelta(days=7)


def record(root, activity_id, day, program):
    files.save_workout(root, activity_id, {
        "activity_id": activity_id, "date": day.isoformat(), "program": program, "sets": [],
    })


def test_week_override_and_default_changes_are_independent(tmp_path):
    settings = tmp_path / "plan.toml"
    settings.write_text('weekdays = ["thu", "tue"]\nprograms = ["back", "legs"]\n', encoding="utf-8")
    assert plan.week_start(SUNDAY) == MONDAY
    assert plan.propose_week(tmp_path, MONDAY) == (Slot(TUESDAY, "back"), Slot(THURSDAY, "legs"))
    plan.save_week(tmp_path, MONDAY, {SATURDAY: "legs"})

    settings.write_text('weekdays = ["wed", "sun"]\nprograms = ["back"]\n', encoding="utf-8")
    assert plan.week(tmp_path, MONDAY) == (Slot(SATURDAY, "legs"),)
    assert plan.week(tmp_path, NEXT_WEEK) == ()
    following = tuple(Slot(slot + timedelta(days=7), "back") for slot in (WEDNESDAY, SUNDAY))
    assert plan.propose_week(tmp_path, NEXT_WEEK) == following
    plan.save_week(tmp_path, NEXT_WEEK, {slot.day: slot.program for slot in following})
    assert plan.week(tmp_path, NEXT_WEEK) == following
    assert plan.week(tmp_path, MONDAY) == (Slot(SATURDAY, "legs"),)


def test_missed_slot_never_carries_over_or_changes_proposal(tmp_path):
    initial = plan.propose_week(tmp_path, MONDAY)
    assert initial == (Slot(MONDAY, "back"), Slot(WEDNESDAY, "legs2"), Slot(FRIDAY, "chest-arm"))
    plan.save_week(tmp_path, MONDAY, {slot.day: slot.program for slot in initial})
    assert plan.next_slot(tmp_path, MONDAY) == initial[0]
    assert plan.next_slot(tmp_path, TUESDAY) == initial[1]
    assert plan.next_slot(tmp_path, SUNDAY) is None
    assert plan.week(tmp_path, MONDAY) == initial
    assert plan.propose_week(tmp_path, NEXT_WEEK) == tuple(
        Slot(slot.day + timedelta(days=7), slot.program) for slot in initial
    )


def test_real_completion_recency_not_previous_order_drives_proposals(tmp_path):
    plan.save_week(tmp_path, MONDAY, {MONDAY: "back", THURSDAY: "legs2", FRIDAY: "legs"})
    record(tmp_path, 1, SATURDAY, "Спина")
    record(tmp_path, 2, WEDNESDAY, "Ноги и пресс")
    record(tmp_path, 3, FRIDAY, "Ноги")  # No explicit link, so this does not count.
    plan.link_activity(tmp_path, MONDAY, 1)
    plan.link_activity(tmp_path, THURSDAY, 2)
    assert [slot.program for slot in plan.propose_week(tmp_path, NEXT_WEEK)] == ["chest-arm", "legs", "legs2"]


def test_same_completion_day_tie_is_stable_and_shoulders_is_opt_in(tmp_path):
    plan.save_week(tmp_path, MONDAY, {MONDAY: "legs2", WEDNESDAY: "back", FRIDAY: "shulders"})
    record(tmp_path, 1, TUESDAY, "Ноги и пресс")
    record(tmp_path, 2, TUESDAY, "Спина")
    plan.link_activity(tmp_path, MONDAY, 1)
    plan.link_activity(tmp_path, WEDNESDAY, 2)
    assert [slot.program for slot in plan.propose_week(tmp_path, NEXT_WEEK)] == ["chest-arm", "legs", "back"]
    (tmp_path / "plan.toml").write_text('programs = ["shulders"]\n', encoding="utf-8")
    assert [slot.program for slot in plan.propose_week(tmp_path, NEXT_WEEK)] == ["shulders"] * 3


def test_local_txt_and_toml_templates_are_resolved_from_config_directory(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.chdir(tmp_path)
    text = home / "custom.txt"
    text.write_text("# Push\nBench press — 3 sets\n", encoding="utf-8")
    toml = home / "custom.toml"
    toml.write_text('name = "Pull"\n[[exercises]]\nname = "Row"\nsets = 3\n', encoding="utf-8")
    (home / "plan.toml").write_text(
        'weekdays = ["tue", "thu"]\nprograms = ["custom.txt", "custom.toml"]\n', encoding="utf-8",
    )
    proposal = (Slot(TUESDAY, str(text)), Slot(THURSDAY, str(toml)))
    assert plan.propose_week(home, MONDAY) == proposal
    plan.save_week(home, MONDAY, {slot.day: slot.program for slot in proposal})
    assert plan.week(home, MONDAY) == proposal
    assert plan.next_slot(home, THURSDAY) == proposal[1]


@pytest.mark.parametrize(("config", "error"), [
    ('cycle = true', "Unknown plan.toml fields"),
    ('weekdays = ["mon", "mon"]', "unique days"),
    ('weekdays = ["Monday"]', "unique days"),
    ('weekdays = [7]', "unique days"),
    ('weekdays = []', "unique days"),
    ('programs = []', "program references"),
    ('programs = [7]', "saved name"),
    ('programs = ["not-a-program"]', "not found"),
])
def test_invalid_config_cannot_persist_a_week(tmp_path, config, error):
    (tmp_path / "plan.toml").write_text(config, encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        plan.save_week(tmp_path, MONDAY, {TUESDAY: "back"})
    assert plan.week(tmp_path, MONDAY) == ()


@pytest.mark.parametrize(("assignments", "error", "message"), [
    pytest.param({TUESDAY: "back", NEXT_WEEK: "legs"}, ValueError, "within the selected week", id="wrong-week"),
    pytest.param({TUESDAY: "back", FRIDAY: "not-a-program"}, ValueError, "not found", id="unknown-program"),
    pytest.param({TUESDAY: "missing.txt"}, FileNotFoundError, None, id="missing-template"),
])
def test_invalid_assignments_leave_preexisting_week_untouched(tmp_path, assignments, error, message):
    plan.save_week(tmp_path, MONDAY, {SUNDAY: "legs"})
    with pytest.raises(error, match=message):
        plan.save_week(tmp_path, MONDAY, assignments)
    assert plan.week(tmp_path, MONDAY) == (Slot(SUNDAY, "legs"),)
    assert plan.week(tmp_path, NEXT_WEEK) == ()


@pytest.mark.parametrize(("name", "contents", "error"), [
    ("broken.toml", 'name = "Missing exercises"\n', "exercises"),
    ("uncounted.txt", "Goblet Squat\n", "fixed set counts"),
])
def test_invalid_template_leaves_preexisting_week_untouched(tmp_path, name, contents, error):
    plan.save_week(tmp_path, MONDAY, {SUNDAY: "legs"})
    template = tmp_path / name
    template.write_text(contents, encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        plan.save_week(tmp_path, MONDAY, {TUESDAY: str(template)})
    assert plan.week(tmp_path, MONDAY) == (Slot(SUNDAY, "legs"),)
    assert plan.week(tmp_path, NEXT_WEEK) == ()


@pytest.mark.parametrize("invalid", [0, -5, True, 2**63])
def test_invalid_activity_id_leaves_slot_unlinked(tmp_path, invalid):
    plan.save_week(tmp_path, MONDAY, {WEDNESDAY: "legs"})
    with pytest.raises(ValueError, match="Invalid Garmin activity ID"):
        plan.link_activity(tmp_path, WEDNESDAY, invalid)
    assert plan.week(tmp_path, MONDAY) == (Slot(WEDNESDAY, "legs"),)


def test_off_day_link_and_invalid_or_duplicate_links(tmp_path):
    plan.save_week(tmp_path, MONDAY, {WEDNESDAY: "legs", FRIDAY: "back"})
    plan.save_week(tmp_path, NEXT_WEEK, {NEXT_WEEK: "legs"})
    record(tmp_path, 44, THURSDAY, "Ноги")
    record(tmp_path, 45, FRIDAY, "Спина")
    assert plan.completion_suggestions(tmp_path, MONDAY) == {FRIDAY: 45}
    assert plan.week(tmp_path, MONDAY) == (Slot(WEDNESDAY, "legs"), Slot(FRIDAY, "back"))

    with pytest.raises(ValueError, match="No confirmed workout"):
        plan.link_activity(tmp_path, THURSDAY, 44)
    with pytest.raises(ValueError, match="No local strength workout"):
        plan.link_activity(tmp_path, WEDNESDAY, 999)
    assert plan.week(tmp_path, MONDAY) == (Slot(WEDNESDAY, "legs"), Slot(FRIDAY, "back"))

    plan.link_activity(tmp_path, WEDNESDAY, 44)
    with pytest.raises(ValueError, match="already linked"):
        plan.link_activity(tmp_path, NEXT_WEEK, 44)
    with pytest.raises(ValueError, match="Cannot change a completed workout"):
        plan.link_activity(tmp_path, WEDNESDAY, 45)
    assert plan.week(tmp_path, MONDAY) == (Slot(WEDNESDAY, "legs", 44), Slot(FRIDAY, "back"))
    assert plan.next_slot(tmp_path, WEDNESDAY) == Slot(FRIDAY, "back")
    assert plan.next_slot(tmp_path, SATURDAY) == Slot(NEXT_WEEK, "legs")
    assert plan.week(tmp_path, NEXT_WEEK) == (Slot(NEXT_WEEK, "legs"),)


def test_overrides_preserve_completed_slots_and_fail_atomically(tmp_path):
    plan.save_week(tmp_path, MONDAY, {MONDAY: "legs", WEDNESDAY: "back"})
    record(tmp_path, 44, MONDAY, "Ноги")
    plan.link_activity(tmp_path, MONDAY, 44)
    with pytest.raises(ValueError, match="Cannot change a completed workout"):
        plan.save_week(tmp_path, MONDAY, {FRIDAY: "back", MONDAY: "chest-arm"})
    assert plan.week(tmp_path, MONDAY) == (Slot(MONDAY, "legs", 44), Slot(WEDNESDAY, "back"))
    plan.save_week(tmp_path, MONDAY, {THURSDAY: "legs", FRIDAY: "legs"})
    assert plan.week(tmp_path, MONDAY) == (Slot(MONDAY, "legs", 44), Slot(THURSDAY, "legs"), Slot(FRIDAY, "legs"))


def test_suggestions_need_exact_title_or_name_and_unique_same_day_match(tmp_path):
    plan.save_week(tmp_path, MONDAY, {TUESDAY: "back", WEDNESDAY: "legs", FRIDAY: "chest-arm"})
    record(tmp_path, 1, TUESDAY, "Спина + плечи")
    record(tmp_path, 2, THURSDAY, "Спина")
    record(tmp_path, 3, WEDNESDAY, "  НОГИ ")
    record(tmp_path, 4, FRIDAY, "chest-arm")
    record(tmp_path, 5, FRIDAY, "Грудь и руки")
    assert plan.completion_suggestions(tmp_path, MONDAY) == {WEDNESDAY: 3}
    assert plan.week(tmp_path, MONDAY) == (Slot(TUESDAY, "back"), Slot(WEDNESDAY, "legs"), Slot(FRIDAY, "chest-arm"))
    plan.link_activity(tmp_path, TUESDAY, 4)
    assert plan.completion_suggestions(tmp_path, MONDAY) == {WEDNESDAY: 3, FRIDAY: 5}
    plan.link_activity(tmp_path, WEDNESDAY, 3)
    assert plan.completion_suggestions(tmp_path, MONDAY) == {FRIDAY: 5}


def test_suggestions_skip_title_shared_by_different_templates(tmp_path):
    for name in ("first", "second"):
        (tmp_path / f"{name}.txt").write_text("# Push\nBench press — 3 sets\n", encoding="utf-8")
    plan.save_week(tmp_path, MONDAY, {MONDAY: "first.txt", WEDNESDAY: "second.txt"})
    record(tmp_path, 1, MONDAY, "Push")
    record(tmp_path, 2, WEDNESDAY, "second")
    assert plan.completion_suggestions(tmp_path, MONDAY) == {WEDNESDAY: 2}
