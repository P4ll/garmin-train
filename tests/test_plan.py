from datetime import date, timedelta

import pytest

from garmin_train.bootstrap import build_workspace
from garmin_train.errors import ConflictError
from garmin_train.models.calendar import Slot, week_start, week_version
from garmin_train.repository.sqlite.journal import Journal
from garmin_train.services.planning import calendar as planning

MONDAY = date(2026, 12, 7)
TUESDAY = MONDAY + timedelta(days=1)
WEDNESDAY = MONDAY + timedelta(days=2)
THURSDAY = MONDAY + timedelta(days=3)
FRIDAY = MONDAY + timedelta(days=4)
SATURDAY = MONDAY + timedelta(days=5)
SUNDAY = MONDAY + timedelta(days=6)
NEXT_WEEK = MONDAY + timedelta(days=7)


def record(root, activity_id, day, program):
    Journal(root).save(activity_id, {
        "activity_id": activity_id, "date": day.isoformat(), "program": program, "sets": [],
    })


def test_week_override_and_default_changes_are_independent(calendar, tmp_path, library):
    settings = tmp_path / "plan.toml"
    settings.write_text('weekdays = ["thu", "tue"]\nprograms = ["back", "legs"]\n', encoding="utf-8")
    assert week_start(SUNDAY) == MONDAY
    assert planning.propose_week(calendar, library, MONDAY) == (Slot(TUESDAY, "back"), Slot(THURSDAY, "legs"))
    planning.save_week(calendar, library, MONDAY, {SATURDAY: "legs"})

    settings.write_text('weekdays = ["wed", "sun"]\nprograms = ["back"]\n', encoding="utf-8")
    assert calendar.week(MONDAY) == (Slot(SATURDAY, "legs"),)
    assert calendar.week(NEXT_WEEK) == ()
    following = tuple(Slot(slot + timedelta(days=7), "back") for slot in (WEDNESDAY, SUNDAY))
    assert planning.propose_week(calendar, library, NEXT_WEEK) == following
    planning.save_week(calendar, library, NEXT_WEEK, {slot.day: slot.program for slot in following})
    assert calendar.week(NEXT_WEEK) == following
    assert calendar.week(MONDAY) == (Slot(SATURDAY, "legs"),)


def test_missed_slot_never_carries_over_or_changes_proposal(calendar, library):
    initial = planning.propose_week(calendar, library, MONDAY)
    assert initial == (Slot(MONDAY, "back"), Slot(WEDNESDAY, "legs2"), Slot(FRIDAY, "chest-arm"))
    planning.save_week(calendar, library, MONDAY, {slot.day: slot.program for slot in initial})
    assert calendar.next_slot(MONDAY) == initial[0]
    assert calendar.next_slot(TUESDAY) == initial[1]
    assert calendar.next_slot(SUNDAY) is None
    assert calendar.week(MONDAY) == initial
    assert planning.propose_week(calendar, library, NEXT_WEEK) == tuple(
        Slot(slot.day + timedelta(days=7), slot.program) for slot in initial
    )


def test_real_completion_recency_not_previous_order_drives_proposals(calendar, tmp_path, library, journal):
    planning.save_week(calendar, library, MONDAY, {MONDAY: "back", THURSDAY: "legs2", FRIDAY: "legs"})
    record(tmp_path, 1, SATURDAY, "Спина")
    record(tmp_path, 2, WEDNESDAY, "Ноги и пресс")
    record(tmp_path, 3, FRIDAY, "Ноги")  # No explicit link, so this does not count.
    planning.link_activity(calendar, journal, MONDAY, 1)
    planning.link_activity(calendar, journal, THURSDAY, 2)
    assert [slot.program for slot in planning.propose_week(calendar, library, NEXT_WEEK)] == ["chest-arm", "legs", "legs2"]


def test_same_completion_day_tie_is_stable_and_shoulders_is_opt_in(calendar, tmp_path, library, journal):
    planning.save_week(calendar, library, MONDAY, {MONDAY: "legs2", WEDNESDAY: "back", FRIDAY: "shulders"})
    record(tmp_path, 1, TUESDAY, "Ноги и пресс")
    record(tmp_path, 2, TUESDAY, "Спина")
    planning.link_activity(calendar, journal, MONDAY, 1)
    planning.link_activity(calendar, journal, WEDNESDAY, 2)
    assert [slot.program for slot in planning.propose_week(calendar, library, NEXT_WEEK)] == ["chest-arm", "legs", "back"]
    (tmp_path / "plan.toml").write_text('programs = ["shulders"]\n', encoding="utf-8")
    assert [slot.program for slot in planning.propose_week(calendar, library, NEXT_WEEK)] == ["shulders"] * 3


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
    workspace = build_workspace(home)
    calendar, library = workspace.calendar, workspace.library
    assert planning.propose_week(calendar, library, MONDAY) == proposal
    planning.save_week(calendar, library, MONDAY, {slot.day: slot.program for slot in proposal})
    assert calendar.week(MONDAY) == proposal
    assert calendar.next_slot(THURSDAY) == proposal[1]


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
def test_invalid_config_cannot_persist_a_week(calendar, tmp_path, config, error, library):
    (tmp_path / "plan.toml").write_text(config, encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        planning.save_week(calendar, library, MONDAY, {TUESDAY: "back"})
    assert calendar.confirmed_week(MONDAY) == (False, ())


@pytest.mark.parametrize(("assignments", "error", "message"), [
    pytest.param({TUESDAY: "back", NEXT_WEEK: "legs"}, ValueError, "within the selected week", id="wrong-week"),
    pytest.param({TUESDAY: "back", FRIDAY: "not-a-program"}, ValueError, "not found", id="unknown-program"),
    pytest.param({TUESDAY: "back", FRIDAY: "missing.txt"}, FileNotFoundError, "missing.txt", id="missing-template"),
])
def test_invalid_assignments_leave_preexisting_week_untouched(calendar, tmp_path, monkeypatch, assignments, error, message, library):
    monkeypatch.chdir(tmp_path)
    planning.save_week(calendar, library, MONDAY, {SUNDAY: "legs"})
    with pytest.raises(error, match=message):
        planning.save_week(calendar, library, MONDAY, assignments)
    assert calendar.week(MONDAY) == (Slot(SUNDAY, "legs"),)
    assert calendar.confirmed_week(NEXT_WEEK) == (False, ())


@pytest.mark.parametrize(("name", "contents", "error"), [
    ("broken.toml", 'name = "Missing exercises"\n', "exercises"),
    ("uncounted.txt", "Goblet Squat\n", "fixed set counts"),
])
def test_invalid_template_leaves_preexisting_week_untouched(calendar, tmp_path, name, contents, error, library):
    planning.save_week(calendar, library, MONDAY, {SUNDAY: "legs"})
    template = tmp_path / name
    template.write_text(contents, encoding="utf-8")
    with pytest.raises(ValueError, match=error):
        planning.save_week(calendar, library, MONDAY, {TUESDAY: "back", FRIDAY: str(template)})
    assert calendar.week(MONDAY) == (Slot(SUNDAY, "legs"),)
    assert calendar.confirmed_week(NEXT_WEEK) == (False, ())


@pytest.mark.parametrize("invalid", [0, -5, True, 2**63])
def test_invalid_activity_id_leaves_slot_unlinked(calendar, invalid, library, journal):
    planning.save_week(calendar, library, MONDAY, {WEDNESDAY: "legs"})
    with pytest.raises(ValueError, match="Invalid Garmin activity ID"):
        planning.link_activity(calendar, journal, WEDNESDAY, invalid)
    assert calendar.week(MONDAY) == (Slot(WEDNESDAY, "legs"),)


@pytest.fixture
def off_day_calendar(calendar, tmp_path, library):
    planning.save_week(calendar, library, MONDAY, {WEDNESDAY: "legs", FRIDAY: "back"})
    planning.save_week(calendar, library, NEXT_WEEK, {NEXT_WEEK: "legs"})
    record(tmp_path, 44, THURSDAY, "Ноги")
    record(tmp_path, 45, FRIDAY, "Спина")
    return calendar


def test_off_day_completion_needs_an_explicit_link(off_day_calendar, library, journal):
    calendar = off_day_calendar
    assert planning.completion_suggestions(calendar, library, journal, MONDAY) == {FRIDAY: 45}
    assert calendar.week(MONDAY) == (Slot(WEDNESDAY, "legs"), Slot(FRIDAY, "back"))

    planning.link_activity(calendar, journal, WEDNESDAY, 44)
    assert calendar.week(MONDAY) == (Slot(WEDNESDAY, "legs", 44), Slot(FRIDAY, "back"))
    assert calendar.next_slot(WEDNESDAY) == Slot(FRIDAY, "back")
    assert calendar.next_slot(SATURDAY) == Slot(NEXT_WEEK, "legs")


@pytest.mark.parametrize(("day", "activity", "error"), [
    (THURSDAY, 45, "No confirmed workout"),
    (FRIDAY, 999, "No local strength workout"),
    (NEXT_WEEK, 44, "already linked"),
    (WEDNESDAY, 45, "Cannot change a completed workout"),
])
def test_rejected_link_preserves_both_weeks(off_day_calendar, day, activity, error, journal):
    calendar = off_day_calendar
    planning.link_activity(calendar, journal, WEDNESDAY, 44)
    with pytest.raises(ValueError, match=error):
        planning.link_activity(calendar, journal, day, activity)
    assert calendar.week(MONDAY) == (Slot(WEDNESDAY, "legs", 44), Slot(FRIDAY, "back"))
    assert calendar.week(NEXT_WEEK) == (Slot(NEXT_WEEK, "legs"),)


def test_overrides_preserve_completed_slots_and_fail_atomically(calendar, tmp_path, library, journal):
    planning.save_week(calendar, library, MONDAY, {MONDAY: "legs", WEDNESDAY: "back"})
    record(tmp_path, 44, MONDAY, "Ноги")
    planning.link_activity(calendar, journal, MONDAY, 44)
    with pytest.raises(ValueError, match="Cannot change a completed workout"):
        planning.save_week(calendar, library, MONDAY, {FRIDAY: "back", MONDAY: "chest-arm"})
    assert calendar.week(MONDAY) == (Slot(MONDAY, "legs", 44), Slot(WEDNESDAY, "back"))
    planning.save_week(calendar, library, MONDAY, {THURSDAY: "legs", FRIDAY: "legs"})
    assert calendar.week(MONDAY) == (Slot(MONDAY, "legs", 44), Slot(THURSDAY, "legs"), Slot(FRIDAY, "legs"))


def test_suggestions_need_exact_title_or_name_and_unique_same_day_match(calendar, tmp_path, library, journal):
    planning.save_week(calendar, library, MONDAY, {TUESDAY: "back", WEDNESDAY: "legs", FRIDAY: "chest-arm"})
    record(tmp_path, 1, TUESDAY, "Спина + плечи")
    record(tmp_path, 2, THURSDAY, "Спина")
    record(tmp_path, 3, WEDNESDAY, "  НОГИ ")
    record(tmp_path, 4, FRIDAY, "chest-arm")
    record(tmp_path, 5, FRIDAY, "Грудь и руки")
    assert planning.completion_suggestions(calendar, library, journal, MONDAY) == {WEDNESDAY: 3}
    assert calendar.week(MONDAY) == (Slot(TUESDAY, "back"), Slot(WEDNESDAY, "legs"), Slot(FRIDAY, "chest-arm"))
    planning.link_activity(calendar, journal, TUESDAY, 4)
    assert planning.completion_suggestions(calendar, library, journal, MONDAY) == {WEDNESDAY: 3, FRIDAY: 5}
    planning.link_activity(calendar, journal, WEDNESDAY, 3)
    assert planning.completion_suggestions(calendar, library, journal, MONDAY) == {FRIDAY: 5}


def test_suggestions_skip_title_shared_by_different_templates(calendar, tmp_path, monkeypatch, library, journal):
    monkeypatch.chdir(tmp_path)
    for name in ("first", "second"):
        (tmp_path / f"{name}.txt").write_text("# Push\nBench press — 3 sets\n", encoding="utf-8")
    planning.save_week(calendar, library, MONDAY, {MONDAY: "first.txt", WEDNESDAY: "second.txt"})
    record(tmp_path, 1, MONDAY, "Push")
    record(tmp_path, 2, WEDNESDAY, "second")
    assert planning.completion_suggestions(calendar, library, journal, MONDAY) == {WEDNESDAY: 2}


def test_week_version_is_checked_during_write_even_if_replaced_by_the_same_template(calendar, library):
    planning.save_week(calendar, library, MONDAY, {MONDAY: "back"})
    version = week_version(*calendar.confirmed_week(MONDAY))
    planning.save_week(calendar, library, MONDAY, {MONDAY: "back"})
    with pytest.raises(ConflictError):
        planning.save_week(calendar, library, MONDAY, {TUESDAY: "legs"}, version=version)
    assert calendar.week(MONDAY) == (Slot(MONDAY, "back"),)
