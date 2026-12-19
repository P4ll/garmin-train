from datetime import date, timedelta

import pytest
from web_helpers import field, make_client

from garmin_train.application.plan import save_week
from garmin_train.domain.cycle import CoachPlan
from garmin_train.domain.plan import week_start
from garmin_train.repositories.cycle import load_plan, save_plan


@pytest.mark.parametrize(
    ("day", "phase"),
    [
        (date(2025, 12, 28), "standard"),
        (date(2025, 12, 29), "hypertrophy"),
        (date(2026, 1, 4), "hypertrophy"),
        (date(2026, 1, 5), "hypertrophy"),
        (date(2026, 1, 11), "hypertrophy"),
        (date(2026, 1, 12), "strength"),
        (date(2026, 1, 18), "strength"),
        (date(2026, 1, 19), "recovery"),
        (date(2026, 1, 25), "recovery"),
        (date(2026, 1, 26), "hypertrophy"),
    ],
)
def test_cycle_repeats_from_the_week_of_the_chosen_start(day, phase):
    assert CoachPlan(cycle_start=date(2025, 12, 31)).phase(day) == phase


@pytest.mark.parametrize(("cycle_start", "day", "phase"), [
    (None, date(2026, 1, 11), "standard"),
    (None, date(2026, 1, 12), "recovery"),
    (None, date(2026, 1, 18), "recovery"),
    (None, date(2026, 1, 19), "standard"),
    (date(2026, 1, 12), date(2026, 1, 14), "recovery"),
    (date(2026, 1, 12), date(2026, 1, 19), "hypertrophy"),
    (date(2026, 1, 12), date(2026, 1, 26), "strength"),
])
def test_deload_overrides_only_its_week_even_without_a_cycle(cycle_start, day, phase):
    plan = CoachPlan(cycle_start=cycle_start, deload_week=date(2026, 1, 14))
    assert plan.phase(day) == phase


def test_no_cycle_or_deload_uses_standard_phase():
    assert CoachPlan().phase(date(2026, 1, 14)) == "standard"


def test_repository_stores_mondays_and_keeps_programs_independent(tmp_path):
    first = CoachPlan({"Жим": (82.5, 8)}, date(2026, 1, 4), date(2026, 1, 15))
    second = CoachPlan({"Жим": (50, 12)})
    assert load_plan(tmp_path, "push") == CoachPlan()

    save_plan(tmp_path, "push", first)
    save_plan(tmp_path, "pull", second)
    assert load_plan(tmp_path, "push") == CoachPlan(first.goals, date(2025, 12, 29), date(2026, 1, 12))
    assert load_plan(tmp_path, "pull") == second

    save_plan(tmp_path, "push", CoachPlan())
    assert load_plan(tmp_path, "push") == CoachPlan()
    assert load_plan(tmp_path, "pull") == second


@pytest.fixture
def coach_form(client, calendar, tmp_path, no_garmin):
    day = date.today() + timedelta(days=7)
    program = tmp_path / "upper.txt"
    program.write_text("# Верх\nЖим — 2 подхода\nРазминка — 1 подход\nТяга — 3 подхода\n", encoding="utf-8")
    save_week(calendar, week_start(day), {day: str(program)})
    page = client.get("/calendar", query_string={"week": day, "day": day})
    assert page.status_code == 200
    assert 'action="/coach/plan"' in page.text
    return {"csrf": field(page, "csrf"), "day": day.isoformat(), "program": str(program)}


def test_calendar_persists_goals_and_dates_then_can_clear_them(client, tmp_path, coach_form):
    redirect = client.post("/coach/plan", data=coach_form | {
        "cycle_start": "2025-12-31", "deload_week": "2026-01-07",
        "kg-1": "82,5", "reps-1": "8",
        "kg-3": "60", "reps-3": "12",
    })
    assert redirect.status_code == 303
    assert redirect.location.startswith("/calendar?")
    assert load_plan(tmp_path, coach_form["program"]) == CoachPlan(
        {"Жим": (82.5, 8), "Тяга": (60, 12)}, date(2025, 12, 29), date(2026, 1, 5)
    )

    reloaded = make_client(tmp_path).get(redirect.location)
    assert reloaded.status_code == 200
    assert field(reloaded, "cycle_start") == "2025-12-29"
    assert field(reloaded, "deload_week") == "2026-01-05"
    assert float(field(reloaded, "kg-1").replace(",", ".")) == 82.5
    assert field(reloaded, "reps-1") == "8"
    assert float(field(reloaded, "kg-3").replace(",", ".")) == 60
    assert field(reloaded, "reps-3") == "12"
    assert 'name="kg-2"' not in reloaded.text
    assert 'name="reps-2"' not in reloaded.text

    response = client.post("/coach/plan", data=coach_form | {
        "cycle_start": "", "deload_week": "", "kg-1": "85", "reps-1": "7", "kg-3": "", "reps-3": "",
    })
    assert response.status_code == 303
    assert load_plan(tmp_path, coach_form["program"]) == CoachPlan({"Жим": (85, 7)})


@pytest.mark.parametrize(("invalid", "message"), [
    pytest.param({"kg-1": kg, "reps-1": reps}, "положительный вес", id=f"kg={kg}-reps={reps}")
    for kg, reps in [
        ("0", "8"), ("-10", "8"), ("nan", "8"), ("1e999", "8"),
        ("50", "0"), ("50", "-1"), ("50", "2.5"), ("50", ""), ("", "8"),
    ]
] + [
    pytest.param({"cycle_start": "2026-02-30"}, "дату цикла", id="invalid-cycle-start"),
    pytest.param({"deload_week": "2026-02-30"}, "дату цикла", id="invalid-deload"),
    pytest.param({"program": "back"}, "больше не запланирована", id="unscheduled-program"),
])
def test_calendar_rejects_invalid_settings_without_changing_saved_plan(client, tmp_path, coach_form, invalid, message):
    saved = CoachPlan({"Жим": (75, 9)}, date(2026, 1, 5))
    save_plan(tmp_path, coach_form["program"], saved)
    response = client.post("/coach/plan", data=coach_form | {"kg-3": "60", "reps-3": "12"} | invalid)
    assert response.status_code == 400
    assert message in response.text
    assert load_plan(tmp_path, coach_form["program"]) == saved
    assert load_plan(tmp_path, "back") == CoachPlan()


def test_calendar_requires_csrf_to_change_a_plan(client, tmp_path, coach_form):
    response = client.post("/coach/plan", data=coach_form | {"csrf": "invalid", "kg-1": "80", "reps-1": "8"})
    assert response.status_code == 403
    assert load_plan(tmp_path, coach_form["program"]) == CoachPlan()


def test_calendar_does_not_persist_a_goal_for_a_duplicate_label(client, tmp_path, coach_form):
    (tmp_path / "upper.txt").write_text("# Верх\nЖим — 2 подхода\nЖим — 3 подхода\n", encoding="utf-8")
    response = client.post("/coach/plan", data=coach_form | {
        "kg-1": "50", "reps-1": "8", "kg-2": "80", "reps-2": "12",
    })
    assert response.status_code == 400
    assert "неоднозначного упражнения" in response.text
    assert load_plan(tmp_path, coach_form["program"]) == CoachPlan()
