from datetime import date

import pytest

from garmin_train.bootstrap import build_workspace
from garmin_train.repository.filesystem import files
from garmin_train.repository.sqlite.journal import Journal
from garmin_train.services.workouts.editor import (
    preview_program,
    remember_corrections,
    review_context,
    working_fields,
)

GOBLET = "SQUAT/GOBLET_SQUAT"
BACK_SQUAT = "SQUAT/BARBELL_BACK_SQUAT"
BENCH = "BENCH_PRESS/BARBELL_BENCH_PRESS"


def active(index, code=None, *, reps=8, weight=25000, confidence=100):
    row = {"setType": "ACTIVE", "messageIndex": index, "repetitionCount": reps, "weight": weight}
    if code is not None:
        category, name = code.split("/")
        row["exercises"] = [{"category": category, "name": name, "probability": confidence}]
    return row


def state(rows):
    return {"sets": {"exerciseSets": rows}, "description": ""}


def log(number, day, title, sets):
    return {"activity_id": number, "date": day, "program": title, "sets": sets}


def review(root, rows, *, program=None, templates=None):
    prior = log(42, "2025-07-07", "Силовая", [])
    fields = working_fields(rows, files.exercise_catalog(), program)
    return review_context(build_workspace(root), prior, rows, fields, program, templates or {})


def template(path, name, sets, code):
    path.write_text(f"# {name}\nДвижение — {sets} [garmin={code}]\n", encoding="utf-8")
    return path


def test_suggests_best_compatible_program_without_applying_it(tmp_path):
    rows = [active(0, GOBLET), {"setType": "REST"}, active(2, GOBLET)]
    malformed = tmp_path / "invalid.txt"
    malformed.write_text("1–8 Приседания", encoding="utf-8")
    candidates = {"invalid.txt": malformed,
                  "bench.txt": template(tmp_path / "bench.txt", "Грудь", 2, BENCH),
                  "short.txt": template(tmp_path / "short.txt", "Силовая", 1, GOBLET),
                  "squat.txt": template(tmp_path / "squat.txt", "Ноги", 2, GOBLET)}

    result = review(tmp_path, rows, templates=candidates)

    assert result["suggested_program"] == {"filename": "squat.txt", "name": "Ноги"}
    group, = result["review_groups"]
    assert [row["number"] for row in group["rows"]] == [1, 2]
    assert group["name"] != "Движение"
    assert all(row["fields"]["exercise"].endswith(GOBLET) for row in group["rows"])


def test_equally_compatible_programs_have_no_suggestion(tmp_path):
    rows = [active(0, GOBLET), {"setType": "REST"}, active(2, GOBLET)]
    candidates = {
        "squat.txt": template(tmp_path / "squat.txt", "Ноги", 2, GOBLET),
        "tie.txt": template(tmp_path / "tie.txt", "Присед", 2, GOBLET),
    }
    assert review(tmp_path, rows, templates=candidates)["suggested_program"] is None


def test_review_matches_previous_workout_by_exercise_and_set_order(tmp_path):
    earlier = log(37, "2025-07-05", "Силовая", [[1, BENCH, 9, 52.5], [2, "Присед", 11, 20],
                                                [3, "Присед", 10, 22.5]])
    earlier["label_keys"] = [None, [1, None, "SQUAT", "GOBLET_SQUAT"], [2, None, "SQUAT", "GOBLET_SQUAT"]]
    for item in (earlier, log(41, "2025-07-06", "Грудь", [[1, GOBLET, 4, 5]]),
                 log(43, "2025-07-08", "Силовая", [[1, GOBLET, 99, 99]])):
        Journal(tmp_path).save(item["activity_id"], item)
    rows = [active(0, GOBLET, confidence=43), active(1, BENCH), active(2, GOBLET), active(3, reps=None)]

    result = review(tmp_path, rows)

    assert result["previous_day"] == date(2025, 7, 5)
    reviewed = [row for group in result["review_groups"] for row in group["rows"]]
    assert [row["previous"] for row in reviewed] == [
        ("11", "20"), ("9", "52.5"), ("10", "22.5"), None,
    ]
    assert [row["issues"] for row in reviewed] == [
        ["неуверенное распознавание"], [], [], ["нет метки Garmin", "не записаны повторы"],
    ]


def test_program_review_keeps_original_measurements_for_comparison(tmp_path):
    path = tmp_path / "legs.toml"
    path.write_text(f'''name = "Присед"
[[exercises]]
name = "Присед"
garmin = "{GOBLET}"
sets = 1
reps = [7]
weight_kg = [23.5]
''', encoding="utf-8")
    rows = [active(0, BACK_SQUAT, reps=12)]
    program = preview_program(build_workspace(tmp_path), path, state(rows))

    result = review(tmp_path, rows, program=program, templates={path.name: path})

    group, = result["review_groups"]
    row, = group["rows"]
    assert group["name"] == "Присед"
    assert result["suggested_program"] is None
    assert row["before"]["exercise"].endswith(BACK_SQUAT)
    assert row["fields"]["reps"] == "7"
    assert row["fields"]["weight"] == "23.5"
    assert row["before"]["reps"] == "12"
    assert row["before"]["weight"] == "25.0"
    assert row["issues"] == ["метка отличается от программы"]


def test_remembers_one_correction_but_suppresses_conflicting_targets(tmp_path):
    rows = [active(0, BACK_SQUAT), active(1)]
    before = state(rows)
    after = state([active(0, GOBLET), active(1, GOBLET)])
    for _ in range(2):
        remember_corrections(build_workspace(tmp_path), before, after)
        result = review(tmp_path, rows)
        known, unknown = [row for group in result["review_groups"] for row in group["rows"]]
        assert known["suggestion"].endswith(GOBLET)
        assert known["fields"]["exercise"].endswith(BACK_SQUAT)
        assert unknown["suggestion"] is None

    remember_corrections(build_workspace(tmp_path), before, state([active(0, BENCH), active(1)]))
    result = review(tmp_path, rows)
    known, unknown = [row for group in result["review_groups"] for row in group["rows"]]
    assert known["suggestion"] is None
    assert known["fields"]["exercise"].endswith(BACK_SQUAT)
    assert unknown["suggestion"] is None


@pytest.mark.parametrize(("original", "corrected"), [
    pytest.param([active(0, BACK_SQUAT)], [active(1, GOBLET)], id="different-set"),
    pytest.param([active(0, BACK_SQUAT), active(1, BACK_SQUAT)],
                 [active(0, GOBLET), active(1, BACK_SQUAT)], id="only-one-copy-corrected"),
])
def test_does_not_suggest_unpaired_or_contextually_ambiguous_corrections(tmp_path, original, corrected):
    remember_corrections(build_workspace(tmp_path), state(original), state(corrected))

    group, = review(tmp_path, original)["review_groups"]
    assert [row["suggestion"] for row in group["rows"]] == [None] * len(original)
