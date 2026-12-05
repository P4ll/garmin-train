import csv
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from garminconnect import Garmin, GarminConnectConnectionError
from garminconnect.exercises import EXERCISES

import garmin_train

ID = 42
ACTIVITY = f"/activity-service/activity/{ID}"
SETS = f"{ACTIVITY}/exerciseSets"
EXAMPLE = Path(__file__).with_name("program.example.toml")


def recorded_rows(count):
    rows = []
    for i in range(count * 2 - 1):
        active = i % 2 == 0
        rows.append({
            "setType": "ACTIVE" if active else "REST",
            "startTime": f"2026-12-01T21:00:{i:02}.0",
            "duration": 24.25 if active else 57,
            "messageIndex": i,
            "wktStepIndex": i // 2,
            "exercises": [{"category": "UNKNOWN", "name": None, "probability": 10}] if active else [],
            "repetitionCount": 9 if active else None,
            "weight": 27500 if active and i == 0 else -1,
        })
    return rows


class GarminTransport:
    def __init__(self, root, count=5):
        self.root = root
        self.rows = recorded_rows(count)
        self.description = "Моя заметка\n"
        self.writes = []
        self.fail_note = False
        self.corrupt_weight = False
        self.api = Garmin()
        self.api.connectapi = self.get
        self.api.client.put = self.put
        self.activity_queries = []
        self.activities = [{"activityId": ID, "activityName": "Силовая", "startTimeLocal": "2026-12-02T00:00:00"}]

    def get(self, url, params=None):
        if url == self.api.garmin_connect_activities:
            self.activity_queries.append(params)
            return deepcopy(self.activities)
        if url == ACTIVITY:
            return {"activityName": "Силовая", "description": self.description,
                    "activityTypeDTO": {"typeKey": "strength_training"},
                    "summaryDTO": {"startTimeLocal": "2026-12-02T00:00:00.0"}}
        if url == SETS:
            return {"activityId": ID, "exerciseSets": deepcopy(self.rows)}
        raise AssertionError(url)

    def put(self, host, url, *, json, api):
        if not list((self.root / "backups").glob("*.json")):
            raise AssertionError("Write attempted before backup")
        self.writes.append(url)
        if url == SETS and int(json["activityId"]) == ID:
            self.rows = deepcopy(json["exerciseSets"])
            if self.corrupt_weight:
                self.rows[0]["weight"] = 13
        elif url == ACTIVITY and int(json["activityId"]) == ID:
            if self.fail_note:
                raise GarminConnectConnectionError("не удалось сохранить заметку")
            self.description = json["description"]
        else:
            raise AssertionError(url)


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.root = Path(directory)
        self.workouts = self.root / "checkout" / "programs" / "workouts"
        self.enterContext(patch.object(garmin_train, "WORKOUTS_DIR", self.workouts))
        programs = self.workouts.parent
        programs.mkdir(parents=True)
        (programs / "pull.txt").write_text(
            "# Тяги\nТяга в Хаммере — 5 подходов\n", encoding="utf-8",
        )
        (programs / "legs.txt").write_text(
            "# Ноги\nСгибание ног сидя — 5 подходов\n", encoding="utf-8",
        )
        self.enterContext(patch.object(garmin_train, "PROGRAMS_DIR", programs))
        self.transport = GarminTransport(self.root)
        self.enterContext(patch.dict("os.environ", {"GARMIN_TRAIN_HOME": directory}))
        self.enterContext(patch.object(garmin_train, "connect", side_effect=lambda _: self.transport.api))

    def cli(self, *argv, answers=""):
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdin", io.StringIO(answers)), redirect_stdout(out), redirect_stderr(err):
            code = garmin_train.main(list(map(str, argv)))
        return code, out.getvalue(), err.getvalue()

    def backups(self):
        return list((self.root / "backups").glob("*.json"))

    def test_preview_and_cancel_never_save(self):
        code, out, _ = self.cli("review", ID, EXAMPLE, "--preview")
        self.assertEqual(code, 0)
        self.assertIn("Подход 2: UNKNOWN → Гоблет-присед", out)
        self.assertIn("Подход 4: UNKNOWN → Моё упражнение", out)
        self.assertEqual(self.cli("review", ID, EXAMPLE, answers="1 0 8 20\nq\n")[0], 0)
        self.assertFalse(self.transport.writes)
        self.assertFalse(self.backups())

    def test_save_export_and_restore_same_activity(self):
        original = deepcopy(self.transport.rows)
        code, out, err = self.cli("review", ID, EXAMPLE, answers="2 1 12 22,125\nsave\n")
        self.assertEqual(code, 0, err)
        self.assertIn("Garmin подтвердил запись", out)
        journal = self.workouts / f"{ID}.json"
        self.assertTrue(journal.is_file())
        self.assertFalse((self.root / "workouts").exists())
        self.assertEqual(self.transport.writes, [SETS, ACTIVITY])
        rows = self.transport.rows
        self.assertEqual(rows[1::2], original[1::2])
        for key in ("startTime", "duration", "messageIndex", "wktStepIndex"):
            self.assertEqual([row[key] for row in rows], [row[key] for row in original])
        self.assertEqual(rows[0]["weight"], 27500)
        self.assertEqual((rows[2]["repetitionCount"], rows[2]["weight"]), (12, 22125))
        self.assertEqual(rows[4]["exercises"][0]["name"], "GOBLET_SQUAT")
        self.assertEqual(rows[6:], original[6:])
        self.assertEqual(self.transport.description, "Моя заметка\n\n\n[garmin-train]\n"
                         "Моё упражнение на тренажёре — подходы 4, 5\n[/garmin-train]")

        path = self.root / "out.csv"
        self.assertEqual(self.cli("export", "2026-12-01", "2026-12-01", path)[0], 1)
        self.assertFalse(path.exists())
        self.assertEqual(self.cli("export", "2026-12-02", "2026-12-02", path)[0], 0)
        with path.open(encoding="utf-8-sig", newline="") as file:
            exported = list(csv.DictReader(file))
        self.assertEqual([r["set"] for r in exported], ["1", "2", "3", "4", "5"])
        self.assertEqual((exported[1]["reps"], exported[1]["weight_kg"]), ("12", "22.125"))
        self.assertEqual((exported[3]["exercise"], exported[3]["weight_kg"]), ("Моё упражнение на тренажёре", ""))
        self.assertEqual(self.cli("export", "2026-12-02", "2026-12-02", path)[0], 1)

        backup, = self.backups()
        self.assertEqual(json.loads(backup.read_text())["before"]["sets"]["exerciseSets"], original)
        self.assertEqual(self.cli("restore", backup, answers="restore\n")[0], 0)
        self.assertEqual(self.transport.rows, original)
        self.assertEqual(self.transport.description, "Моя заметка\n")
        self.assertFalse(journal.exists())
        self.assertEqual(self.cli("export", "2026-12-02", "2026-12-02", self.root / "restored.csv")[0], 1)

    def test_count_mismatch_requires_assignment_and_keeps_actual_slots(self):
        self.transport = GarminTransport(self.root, count=2)
        code, out, err = self.cli("review", ID, EXAMPLE, answers="save\n2 1 . NaN\n2 1 - 0\n1 0\nsave\n")
        self.assertEqual(code, 0, err)
        self.assertIn("Подходы нельзя однозначно распределить", out)
        self.assertIn("Подход 1: выбери упражнение", err)
        self.assertIn("Вес должен быть", err)
        one, rest, two = self.transport.rows
        self.assertEqual((one["exercises"][0]["category"], rest["setType"]), ("UNKNOWN", "REST"))
        self.assertEqual((two["repetitionCount"], two["weight"]), (None, 0))
        self.assertEqual(self.transport.writes, [SETS])

    def test_concurrent_edit_refuses_to_overwrite(self):
        def change_and_save(_):
            self.transport.rows[0]["repetitionCount"] = 99
            return "save"

        with patch("builtins.input", change_and_save):
            code, _, err = self.cli("review", ID, EXAMPLE)
        self.assertEqual(code, 1)
        self.assertIn("изменилась во время предпросмотра", err)
        self.assertFalse(self.transport.writes)

    def test_readback_difference_not_archived(self):
        self.transport.corrupt_weight = True
        code, _, err = self.cli("review", ID, EXAMPLE, answers="save\n")
        self.assertEqual(code, 1)
        self.assertIn("не подтвердило правки", err)
        self.assertFalse((self.workouts / f"{ID}.json").exists())
        self.assertEqual(len(self.backups()), 1)

    def test_partial_write_can_be_restored_but_new_edits_are_not_overwritten(self):
        original = deepcopy(self.transport.rows)
        self.transport.fail_note = True
        code, _, err = self.cli("review", ID, EXAMPLE, answers="save\n")
        self.assertEqual(code, 1)
        self.assertIn("не удалось сохранить заметку", err)
        self.assertNotEqual(self.transport.rows, original)
        self.assertEqual(self.transport.description, "Моя заметка\n")
        backup, = self.backups()
        self.transport.description = "Новая заметка"
        code, _, err = self.cli("restore", backup, answers="restore\n")
        self.assertEqual(code, 1)
        self.assertIn("могло бы её затереть", err)
        self.transport.description = "Моя заметка\n"
        self.assertEqual(self.cli("restore", backup, answers="restore\n")[0], 0)
        self.assertEqual(self.transport.rows, original)


    def test_latest_pasted_program_changes_only_exercises(self):
        original = deepcopy(self.transport.rows)
        text = ("# Верх А\n"
                "1. Жим штанги лёжа — 3×8 по 60 кг\n\n"
                "- Goblet Squat — 2 подхода по 15 с весом 50 кг\n"
                ".\n")
        code, out, err = self.cli("latest", answers=text + "1 1 100 500\nsave\n")
        self.assertEqual(code, 0, err)
        self.assertIn("Последняя силовая:", out)
        self.assertIn("можно менять только упражнение", err)
        self.assertEqual(self.transport.activity_queries, [
            {"start": "0", "limit": "1", "activityType": "fitness_equipment", "activitySubType": "strength_training"},
        ])
        actual, expected = self.transport.rows, deepcopy(original)
        for row, label in zip(expected[::2], [
            ("BENCH_PRESS", "BARBELL_BENCH_PRESS"),
            ("BENCH_PRESS", "BARBELL_BENCH_PRESS"),
            ("BENCH_PRESS", "BARBELL_BENCH_PRESS"),
            ("SQUAT", "GOBLET_SQUAT"),
            ("SQUAT", "GOBLET_SQUAT"),
        ], strict=True):
            row["exercises"] = [{"category": label[0], "name": label[1], "probability": 100.0}]
        self.assertEqual(actual, expected)
        self.assertEqual(self.transport.writes, [SETS])

        exported = self.root / "latest.csv"
        self.assertEqual(self.cli("export", "2026-12-02", "2026-12-02", exported)[0], 0)
        with exported.open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))
        self.assertEqual((rows[0]["program"], rows[0]["exercise"], rows[0]["reps"], rows[0]["weight_kg"]),
                         ("Верх А", "Жим штанги лёжа", "9", "27.5"))

    def test_latest_ambiguous_catalog_match_can_be_saved_as_alias(self):
        text = "Жим гантелей на наклонной скамье\n.\n"
        code, out, err = self.cli("latest", "--preview", answers=text)
        self.assertEqual(code, 0, err)
        self.assertIn("в заметку; код Garmin не меняется", out)
        self.assertFalse(self.transport.writes)
        code, _, err = self.cli("latest", answers=text + "code 1 BENCH_PRESS/INCLINE_DUMBBELL_BENCH_PRESS\nsave\n")
        self.assertEqual(code, 0, err)
        self.assertEqual([row["exercises"][0]["name"] for row in self.transport.rows[::2]],
                         ["INCLINE_DUMBBELL_BENCH_PRESS"] * 5)
        code, out, err = self.cli("latest", "--preview", answers=text)
        self.assertEqual(code, 0, err)
        self.assertIn("BENCH_PRESS/INCLINE_DUMBBELL_BENCH_PRESS", out)

    def test_latest_uncounted_program_requires_assignment_when_not_unique(self):
        self.transport = GarminTransport(self.root, count=3)
        text = "Goblet Squat\nClose-Grip Barbell Bench Press\n.\n"
        code, out, err = self.cli("latest", answers=text + "save\n1 1\n2 0\n3 2\nsave\n")
        self.assertEqual(code, 0, err)
        self.assertIn("нельзя однозначно распределить", out)
        self.assertIn("Подход 1: выбери упражнение", err)
        self.assertEqual([row["exercises"][0]["category"] for row in self.transport.rows[::2]],
                         ["SQUAT", "UNKNOWN", "BENCH_PRESS"])

    def test_latest_rejects_empty_program_and_exits_if_no_strength_activities(self):
        code, _, err = self.cli("latest", answers="\n.\n")
        self.assertEqual(code, 1)
        self.assertIn("Программа пуста", err)
        self.transport.activities = []
        code, out, err = self.cli("latest")
        self.assertEqual(code, 0, err)
        self.assertIn("Силовые тренировки не найдены", out)
        self.assertFalse(self.transport.writes)

    def test_latest_parses_16_numbered_sets_without_touching_measurements(self):
        self.transport = GarminTransport(self.root, count=16)
        weights = [None, 55, 75, 85, 85, 20, 40, 40, 55, 65, 70, 40, 40, 40, None, None]
        reps = [4, 15, 12, 6, 10, 12, 12, 12, 10, 9, 10, 12, 12, 10, 15, 12]
        for row, weight, count in zip(self.transport.rows[::2], weights, reps, strict=True):
            row["weight"] = -1 if weight is None else weight * 1000
            row["repetitionCount"] = count
        for number, category in ((2, "BENCH_PRESS"), (6, "ROW"), (7, "ROW"), (8, "ROW"), (13, "ROW")):
            self.transport.rows[2 * (number - 1)]["exercises"][0]["category"] = category
        original = deepcopy(self.transport.rows)
        text = ("1. разминка\n"
                "2. тяга верхнего блока сидя\n"
                "3. тяга верхнего блока сидя\n"
                "4. тяга верхнего блока сидя\n"
                "5. тяга верхнего блока сидя\n"
                "6, 7, 8 тяга т грифа\n"
                "9, 10, 11 тяга блока сидя к животу\n"
                "12 - 14 тяга в хаммере на себя по очередно\n"
                "15 - 16 гиперэкстензия\n.\n")
        code, _, err = self.cli("latest", answers=text + "save\n")
        self.assertEqual(code, 0, err)
        expected = ([("WARM_UP", None)] + [("PULL_UP", "LAT_PULLDOWN")] * 4
                    + [("ROW", "T_BAR_ROW")] * 3 + [("ROW", "SEATED_CABLE_ROW")] * 3
                    + [None] * 3 + [("HYPEREXTENSION", None)] * 2)
        for row, target in zip(original[::2], expected, strict=True):
            if target:
                row["exercises"] = [{"category": target[0], "name": target[1], "probability": 100.0}]
        self.assertEqual(self.transport.rows, original)
        self.assertIn("тяга в хаммере на себя по очередно — подходы 12, 13, 14", self.transport.description)

    def test_latest_leg_day_corrects_exercises_without_changing_measurements(self):
        self.transport = GarminTransport(self.root, count=16)
        existing = {1: ("WARM_UP", None), 13: ("BENCH_PRESS", None),
                    15: ("HYPEREXTENSION", None), 16: ("HYPEREXTENSION", None)}
        existing.update(dict.fromkeys(range(2, 6), ("SQUAT", "LEG_PRESS")))
        for number, (category, name) in existing.items():
            self.transport.rows[2 * (number - 1)]["exercises"] = [
                {"category": category, "name": name, "probability": 90},
            ]
        expected = deepcopy(self.transport.rows)
        movements = {
            "сгибание ног сидя в блочном тренажёре": ("LEG_CURL", "WEIGHTED_LEG_CURL"),
            "подъём на гаке на икры": ("CALF_RAISE", "WEIGHTED_STANDING_CALF_RAISE"),
            "молитва на пресс": ("CRUNCH", "KNEELING_CABLE_CRUNCH"),
        }
        for first, (category, name) in enumerate(movements.values()):
            for row in expected[10 + first * 6:16 + first * 6:2]:
                row["exercises"] = [{"category": category, "name": name, "probability": 100.0}]
        text = ("разминка\n" + "жим ногами\n" * 4
                + "".join(f"{name}\n" * 3 for name in movements)
                + "гиперэкстензия\n" * 2 + ".\nsave\n")
        code, _, err = self.cli("latest", answers=text)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.transport.rows, expected)
        self.assertEqual(self.transport.writes, [SETS])

    def test_programs_and_unknown_program_do_not_connect_to_garmin(self):
        with patch.object(garmin_train, "connect", side_effect=AssertionError("Garmin не нужен")):
            code, out, err = self.cli("programs")
            self.assertEqual(code, 0, err)
            self.assertEqual(out.splitlines(), ["legs", "pull"])
            code, _, err = self.cli("apply", "../pull", "--preview")
            self.assertEqual(code, 1)
            self.assertIn("Нет программы", err)

    def test_apply_saved_programs_loads_preview_and_saves_exact_exercise_name(self):
        code, out, err = self.cli("apply", "legs", "--preview")
        self.assertEqual(code, 0, err)
        self.assertIn("Подход 5: UNKNOWN → Сгибание ног сидя", out)
        self.assertFalse(self.transport.writes)

        code, _, err = self.cli("apply", "pull", answers="save\n")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.transport.writes, [SETS])
        data = json.loads((self.workouts / f"{ID}.json").read_text(encoding="utf-8"))
        self.assertEqual(data["program"], "Тяги")
        for row, log in zip(self.transport.rows[::2], data["sets"], strict=True):
            self.assertEqual(row["exercises"][0]["name"], "WEIGHTED_ROW")
            self.assertEqual(log[1], "Тяга в Хаммере")

    def test_apply_does_not_guess_when_workout_has_an_extra_set(self):
        self.transport = GarminTransport(self.root, count=6)
        code, out, err = self.cli("apply", "legs", answers="save\nq\n")
        self.assertEqual(code, 0, err)
        self.assertIn("Подход 6: UNKNOWN → ?", out)
        self.assertIn("Подход 1: выбери упражнение", err)
        self.assertFalse(self.transport.writes)

    def test_latest_numbered_sets_reject_duplicates_and_out_of_bounds(self):
        for text, error in [
            ("1–3 Goblet Squat\n3, 5 Lat Pull-down\n", "Подход 3 указан больше одного раза"),
            ("1–6 Goblet Squat\n", "Подхода 6 нет"),
            ("5–1 Goblet Squat\n", "Неверный номер или диапазон"),
            ("1–2–3 Goblet Squat\n", "Неверный номер или диапазон"),
            ("1–3 Goblet Squat\nLat Pull-down\n", "Укажи номера подходов на всех строках"),
        ]:
            with self.subTest(text=text):
                code, _, err = self.cli("latest", answers=text + ".\nsave\n")
                self.assertEqual(code, 1)
                self.assertIn(error, err)
        self.assertFalse(self.transport.writes)

    def test_latest_numbered_gap_requires_explicit_choice(self):
        text = "1, 3–5 Goblet Squat\n.\n"
        code, out, err = self.cli("latest", answers=text + "save\n2 0\nsave\n")
        self.assertEqual(code, 0, err)
        self.assertIn("Подход 2: UNKNOWN → ?", out)
        self.assertIn("Подход 2: выбери упражнение", err)
        self.assertEqual([row["exercises"][0]["category"] for row in self.transport.rows[::2]],
                         ["SQUAT", "UNKNOWN", "SQUAT", "SQUAT", "SQUAT"])


class CatalogTest(unittest.TestCase):
    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = garmin_train.main(["catalog", *args])
        return status, out.getvalue(), err.getvalue()

    def test_full_catalog_is_browsable_without_sign_in(self):
        with patch.object(garmin_train, "connect", side_effect=AssertionError("Каталог не требует входа")):
            code, out, err = self.cli("--tsv")
        self.assertEqual(code, 0, err)
        rows = list(csv.reader(io.StringIO(out), delimiter="\t"))
        codes = {row[0] for row in rows[1:]}
        self.assertEqual(len(codes), len(rows) - 1)
        for entry in EXERCISES:
            category, variant = entry["category"], entry["exercise"]
            self.assertIn(category if category == variant else f"{category}/{variant}", codes)
        self.assertIn("SLED/PULL", codes)

    def test_filter_and_sort_by_muscle(self):
        code, out, err = self.cli("--sort", "muscle", "--tsv")
        self.assertEqual(code, 0, err)
        rows = list(csv.reader(io.StringIO(out), delimiter="\t"))[1:]
        groups = [row[4].split(", ")[0] for row in rows]
        self.assertEqual(groups, sorted(groups, key=lambda name: (name == "—", name.casefold())))
        code, out, err = self.cli("тяга т-грифа", "--muscle", "широчайшие", "--tsv")
        self.assertEqual(code, 0, err)
        self.assertIn("ROW/T_BAR_ROW\tТяга Т-грифа\tТяга штанги с одной стороны", out)
        code, out, err = self.cli("тяга т-грифа", "--muscle", "BICEPS")
        self.assertEqual(code, 0, err)
        self.assertIn("Упражнения не найдены", out)
        code, _, err = self.cli("--muscle", "неизвестно")
        self.assertEqual(code, 1)
        self.assertIn("Неизвестная группа мышц", err)

    def test_bad_garmin_translation_is_searchable_but_does_not_rename_sets(self):
        code, out, err = self.cli("скручивания с гантелями", "--tsv")
        self.assertEqual(code, 0, err)
        self.assertIn("BENCH_PRESS/DUMBBELL_FLOOR_PRESS\tЖим гантелей лёжа на полу", out)
        _, exercises, _ = garmin_train.parse_text_program(
            "Жим гантелей лёжа на полу\nСкручивания с гантелями\n", "Верх", {},
        )
        self.assertEqual(exercises[0].code, ("BENCH_PRESS", "DUMBBELL_FLOOR_PRESS"))
        self.assertNotEqual(exercises[1].code, exercises[0].code)

    def test_catalog_table_groups_exercises_and_fits_terminal_width(self):
        for width in (80, 42):
            with self.subTest(width=width), patch.dict("os.environ", {"COLUMNS": str(width)}):
                code, out, err = self.cli("жим штанги лёжа на скамье с наклоном вниз", "--sort", "muscle")
                self.assertEqual(code, 0, err)
                self.assertIn("\nГрудь\n", out)
                self.assertIn("BENCH_PRESS/DECLINE_BARBELL_BENCH_PRESS", out)
                self.assertIn("EN:", out)
                self.assertNotIn("\t", out)
                self.assertLessEqual(max(map(len, out.splitlines())), width)
                self.assertEqual("│" in out, width >= 72)


class LoginTest(unittest.TestCase):
    def test_first_login_saves_and_next_launch_reuses_session(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        first, resumed = Garmin("user@example.test", "password"), Garmin()

        def sign_in(*_, **__):
            first.client.di_token = "access-token"
            first.client.di_refresh_token = "refresh-token"
            first.client.di_client_id = "client-id"
            return None, None

        dump = first.client.dump

        def persist(path):
            if save.call_count == 1:
                raise PermissionError("first save failed")
            dump(path)

        with (
            patch.object(first.client, "login", side_effect=sign_in) as login,
            patch.object(first.client, "dump", side_effect=persist) as save,
            patch.object(first, "_load_profile_and_settings"),
            patch.object(garmin_train, "Garmin", return_value=first),
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input", return_value="user@example.test"),
            patch.object(garmin_train, "getpass", return_value="password"),
        ):
            garmin_train.connect(root)
        login.assert_called_once()

        with (
            patch.object(resumed, "_load_profile_and_settings"),
            patch.object(garmin_train, "Garmin", return_value=resumed),
            patch("sys.stdin.isatty", return_value=False),
            patch("builtins.input", side_effect=AssertionError("Повторный вход запросил пароль")),
        ):
            self.assertEqual(garmin_train.connect(root).client.di_refresh_token, "refresh-token")


if __name__ == "__main__":
    unittest.main()
