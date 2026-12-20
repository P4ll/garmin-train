from datetime import date

import pytest
from garmin_helpers import GarminReads
from web_helpers import field, submit

from garmin_train.repository.sqlite.journal import Journal
from garmin_train.services.planning import calendar as planning

pytestmark = pytest.mark.usefixtures("no_garmin")
MONDAY = date(2026, 11, 30)
DAY = date(2026, 12, 2)


def test_import_suggests_reordered_plan_without_writing_or_replacing_targets(tmp_path, client, calendar, library):
    path = tmp_path / "full.toml"
    path.write_text(
        """name = "Силовая А"
[[exercises]]
name = "Присед"
garmin = "SQUAT/GOBLET_SQUAT"
sets = 2
reps = [10, 10]
weight_kg = [20, 22.5]
[[exercises]]
name = "Жим"
garmin = "BENCH_PRESS/BARBELL_BENCH_PRESS"
sets = 2
""",
        encoding="utf-8",
    )
    planning.save_week(calendar, library, MONDAY, {MONDAY: str(path), DAY: "back"})
    path.write_text(path.read_text().replace("22.5", "50"), encoding="utf-8")
    rows = [
        {
            "setType": "ACTIVE",
            "messageIndex": i,
            "repetitionCount": reps,
            "weight": weight,
            "exercises": [{"category": category, "name": variant}],
        }
        for i, (category, variant, reps, weight) in enumerate(
            [
                ("BENCH_PRESS", "BARBELL_BENCH_PRESS", 12, 60000),
                ("BENCH_PRESS", "BARBELL_BENCH_PRESS", 12, 60000),
                ("SQUAT", "GOBLET_SQUAT", 10, 20000),
                ("SQUAT", "GOBLET_SQUAT", 9, 22500),
            ]
        )
    ]
    assert GarminReads({72: {"exerciseSets": rows}}).sync(tmp_path).with_sets == 1
    before = Journal(tmp_path).read(72)
    assert 'href="/workouts/72"' in client.get("/journal").text
    page = client.get(f"/calendar?week={MONDAY}")
    assert 'value="72" selected' in page.text
    text = client.get("/workouts/72").text
    assert "Похожая тренировка" in text and "Силовая А" in text and "4 из 4" in text
    assert "Порядок упражнений изменился" in text
    assert "10 × 22,5" in text and "9 × 22,5" in text and "от плана: № 4" in text
    assert "10 × 50" not in text
    assert "Подтвердить в календаре" in text
    assert not calendar.linked_activity_ids()
    submit(client, "/link", day=MONDAY, activity=72, link_version=field(page, "link_version"))
    assert calendar.linked_activity_ids() == {72}
    linked = client.get("/workouts/72").text
    assert "Силовая А" in linked and "4 из 4" in linked and "10 × 22,5" in linked
    assert "Подтвердить в календаре" not in linked
    assert Journal(tmp_path).read(72) == before


def test_local_review_compares_with_past_only_and_marks_missing_data(client, tmp_path, calendar, library, journal):
    path = tmp_path / "gym.txt"
    path.write_text("# Зал\nЖим — 2 подхода\nТяга — 1 подход\n", encoding="utf-8")
    planning.save_week(calendar, library, MONDAY, {DAY: str(path)})
    Journal(tmp_path).save_weight_steps(str(path), {"Жим": 2.5})
    for ident, weight in [(1, 30), (2, 35), (3, 100)]:
        Journal(tmp_path).save(
            ident,
            {
                "activity_id": ident,
                "date": f"2026-12-0{ident}",
                "program": "Зал",
                "sets": [[1, "Жим", 12, 60, 30], [2, "Жим", 12, 60, 32], [3, "Тяга", 10, weight, 30]],
            },
        )
    planning.link_activity(calendar, journal, DAY, 2)
    text = client.get("/workouts/2").text
    assert "1790 кг" in text and "+2,9%" in text
    assert "Личный рекорд" in text and "10 × 30" in text and "10 × 100" not in text
    assert "Следующий раз · 62,5 кг" in text
    log = Journal(tmp_path).read(2)
    log["sets"][-1] = [3, "UNKNOWN", None, None, 30]
    Journal(tmp_path).save(2, log)
    text = client.get("/workouts/2").text
    assert "2 из 3" in text and "Не выполнено" in text
    assert "Неполные данные" in text and "% к прошлой" not in text
    assert "1440 кг" in text and "Личный рекорд" not in text
    assert "№ 3 · Нет метки Garmin · нет повторов — возможно, «Тяга»" in text
    assert 'href="/workouts/2/edit"' in text


def test_ambiguous_match_keeps_unplanned_session_local(client, tmp_path, calendar, library):
    for name in ("a", "b"):
        (tmp_path / f"{name}.txt").write_text(
            f"# {name}\nТяга — 1 подход\nЖим — 1 подход\n", encoding="utf-8"
        )
    planning.save_week(calendar, library, MONDAY, {MONDAY: "a.txt", DAY: "b.txt"})
    Journal(tmp_path).save(
        42,
        {
            "date": str(DAY),
            "activity_id": 42,
            "program": "Силовая",
            "sets": [[1, "Тяга", 8, 30, 20], [2, "Жим", 8, 40, 20]],
        },
    )
    text = client.get("/workouts/42").text
    assert "План не определён" in text and "560 кг" in text
    assert "Подтвердить в календаре" not in text
    assert not calendar.linked_activity_ids()
