import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import pytest

from garmin_train.actions import plan
from garmin_train.domain.plan import Slot, week_start
from garmin_train.domain.programs import Exercise
from garmin_train.repository.calendar import Calendar

MONDAY = date(2026, 12, 7)


def test_review_keeps_confirmed_title_codes_and_targets_after_template_changes(tmp_path: Path, library) -> None:
    template = tmp_path / "original.toml"
    template.write_text(
        'name="Original program"\n'
        '[[exercises]]\nname="Bench"\ngarmin="BENCH_PRESS/BARBELL_BENCH_PRESS"\n'
        'sets=3\nreps=[12,".","-"]\nweight_kg=[17.125,0,"-"]\nrest_seconds=90\n'
        '[[exercises]]\nname="Warmup"\ngarmin="-"\nsets=1\nrest_seconds=0\n',
        encoding="utf-8",
    )
    reference = str(template)
    calendar = Calendar(tmp_path)
    plan.save_week(calendar, library, MONDAY, {MONDAY: reference})
    original = [
        Exercise(
            "Bench", 3, ("BENCH_PRESS", "BARBELL_BENCH_PRESS"),
            ({"repetitionCount": 12, "weight": 17125}, {"weight": 0}, {"repetitionCount": None, "weight": -1}),
            90,
        ),
        Exercise("Warmup", 1, None, rest_seconds=0),
    ]

    template.write_text('name="Edited program"\n[[exercises]]\nname="Cooldown"\nsets=1\n', encoding="utf-8")
    assert library.load(reference) == ("Edited program", [Exercise("Cooldown", 1, None)])
    assert plan.review_plans_for(Calendar(tmp_path), library, {31: MONDAY})[31] == [
        (Slot(MONDAY, reference), "Original program", original, True),
    ]

    calendar.link(MONDAY, 31, MONDAY)
    plan.save_week(calendar, library, MONDAY, {MONDAY: reference})
    template.unlink()
    assert plan.review_plans_for(Calendar(tmp_path), library, {31: MONDAY})[31] == [
        (Slot(MONDAY, reference, 31), "Original program", original, True),
    ]


def test_moving_unlinking_and_relinking_preserve_snapshot(tmp_path: Path, library) -> None:
    calendar = Calendar(tmp_path)
    template = tmp_path / "circuit.txt"
    template.write_text("# Circuit\nWarmup: 2\n", encoding="utf-8")
    reference = str(template)
    plan.save_week(calendar, library, MONDAY, {MONDAY: reference})
    template.unlink()

    (slot,) = calendar.week(MONDAY)
    assert slot.version is not None
    target = MONDAY + timedelta(days=21)
    calendar.move(MONDAY, target, slot.version)
    assert calendar.confirmed_week(MONDAY) == (True, ())
    calendar.link(target, 41, MONDAY)
    exercises = [Exercise("Warmup", 2, None)]
    linked = plan.review_plans_for(calendar, library, {41: MONDAY})[41]
    assert linked == [(Slot(target, reference, 41), "Circuit", exercises, True)]
    slot = linked[0][0]
    assert slot.version is not None

    calendar.unlink(target, 41, slot.version)
    assert plan.review_plans_for(calendar, library, {41: MONDAY})[41] == []
    assert plan.review_plans_for(calendar, library, {41: target})[41] == [(Slot(target, reference), "Circuit", exercises, True)]
    calendar.link(target, 42, MONDAY)
    assert plan.review_plans_for(Calendar(tmp_path), library, {42: MONDAY})[42] == [(Slot(target, reference, 42), "Circuit", exercises, True)]


def test_unlinked_review_lists_only_available_confirmed_slots_within_seven_days(tmp_path: Path, library) -> None:
    calendar = Calendar(tmp_path)
    actual = MONDAY + timedelta(days=2)
    days = {offset: actual + timedelta(days=offset) for offset in (-8, -7, -2, 0, 7, 8)}
    for monday in sorted({week_start(day) for day in days.values()}):
        plan.save_week(calendar, library, monday, {day: "back" for day in days.values() if week_start(day) == monday})
    calendar.link(days[-2], 51, actual)

    review = plan.review_plans_for(calendar, library, {52: actual})[52]
    assert [slot for slot, _, _, _ in review] == [Slot(days[offset], "back") for offset in (-7, 0, 7)]
    assert calendar.linked_activity_ids() == {51}
    assert [slot for slot, _, _, _ in plan.review_plans_for(calendar, library, {51: actual})[51]] == [Slot(days[-2], "back", 51)]


@pytest.mark.parametrize(("day", "planned"), [
    pytest.param(date.min, date(1, 1, 8), id="minimum"),
    pytest.param(date.max, date(9999, 12, 24), id="maximum"),
])
def test_review_window_includes_seventh_day_at_date_limits(calendar: Calendar, day: date, planned: date, library) -> None:
    plan.save_week(calendar, library, week_start(planned), {planned: "back"})
    assert [slot for slot, *_ in plan.review_plans_for(calendar, library, {61: day})[61]] == [Slot(planned, "back")]


def test_legacy_review_uses_live_template_when_available(tmp_path: Path, library) -> None:
    template = tmp_path / "legacy.txt"
    template.write_text("# Current title\nWarmup: 3\n", encoding="utf-8")
    reference = str(template)
    with closing(sqlite3.connect(tmp_path / "training.sqlite3")) as db, db:
        db.execute("""create table calendar_slots (
            day text primary key not null, program text not null, title text not null,
            activity_id integer unique, activity_day text, version text not null
        )""")
        db.execute(
            "insert into calendar_slots values (?, ?, ?, ?, ?, ?)",
            (MONDAY.isoformat(), reference, "Confirmed title", 71, MONDAY.isoformat(), "legacy-version"),
        )
    calendar = Calendar(tmp_path)
    slot = Slot(MONDAY, reference, 71)
    assert plan.review_plans_for(calendar, library, {71: MONDAY})[71] == [
        (slot, "Current title", [Exercise("Warmup", 3, None)], False),
    ]

    template.unlink()
    assert plan.review_plans_for(Calendar(tmp_path), library, {71: MONDAY})[71] == [(slot, "Confirmed title", [], False)]
