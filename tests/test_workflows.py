import csv
import json
from copy import deepcopy
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest
from garminconnect import Garmin, GarminConnectConnectionError

from garmin_train import handlers
from garmin_train.coach import recommend
from garmin_train.programs import Exercise
from garmin_train.repositories import files, garmin

ID = 42
ACTIVITY = f"/activity-service/activity/{ID}"
SETS = f"{ACTIVITY}/exerciseSets"
EXAMPLE = Path(__file__).resolve().parents[1] / "program.example.toml"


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
    def __init__(self, root, count=5, activity_id=ID):
        self.root = root
        self.id = activity_id
        self.activity = f"/activity-service/activity/{activity_id}"
        self.sets = f"{self.activity}/exerciseSets"
        self.rows = recorded_rows(count)
        self.description = "My note\n"
        self.writes = []
        self.fail_note = False
        self.corrupt_weight = False
        self.api = Garmin()
        self.api.connectapi = self.get
        self.api.client.put = self.put
        self.activity_queries = []
        self.activities = [{"activityId": activity_id, "activityName": "Strength workout",
                            "startTimeLocal": "2026-12-02T00:00:00"}]

    def get(self, url, params=None):
        if url == self.api.garmin_connect_activities:
            self.activity_queries.append(params)
            start = int(params["start"])
            return deepcopy(self.activities[start:start + int(params["limit"])])
        if url == self.activity:
            return {"activityName": "Strength workout", "description": self.description,
                    "activityTypeDTO": {"typeKey": "strength_training"},
                    "summaryDTO": {"startTimeLocal": "2026-12-02T00:00:00.0"}}
        if url == self.sets:
            return {"activityId": self.id, "exerciseSets": deepcopy(self.rows)}
        raise AssertionError(url)

    def put(self, host, url, *, json, api):
        if not list((self.root / "backups").glob("*.json")):
            raise AssertionError("Write attempted before backup")
        self.writes.append(url)
        if url == self.sets and int(json["activityId"]) == self.id:
            self.rows = deepcopy(json["exerciseSets"])
            if self.corrupt_weight:
                self.rows[0]["weight"] = 13
        elif url == self.activity and int(json["activityId"]) == self.id:
            if self.fail_note:
                raise GarminConnectConnectionError("Could not save the note")
            self.description = json["description"]
        else:
            raise AssertionError(url)


class TestWorkflow:
    @pytest.fixture(autouse=True)
    def _setup(self, tmp_path, monkeypatch, run_cli):
        self.root = tmp_path
        programs = tmp_path / "checkout" / "programs"
        programs.mkdir(parents=True)
        (programs / "pull.txt").write_text(
            "# Pull\nWeighted Row — 5 sets\n", encoding="utf-8",
        )
        (programs / "legs.txt").write_text(
            "# Legs\nWeighted Leg Curl — 5 sets\n", encoding="utf-8",
        )
        monkeypatch.setattr(files, "PROGRAMS_DIR", programs)
        self.transport = GarminTransport(tmp_path)
        monkeypatch.setenv("GARMIN_TRAIN_HOME", str(tmp_path))
        monkeypatch.setattr(handlers, "_connect", lambda _: garmin.GarminRepository(self.transport.api))
        self.cli = run_cli

    def backups(self):
        return list((self.root / "backups").glob("*.json"))

    def test_edit_browses_catalog_and_saves_only_selected_working_sets(self):
        original = deepcopy(self.transport.rows)
        code, out, err = self.cli(
            "--lang", "ru", "edit", ID,
            answers="1-2\nn\np\n/zzzznothing\n/\n/жим штанги лёжа\n"
                    "/BENCH_PRESS/BARBELL_BENCH_PRESS\n1\nmeasure 2 11 32,5\nsave\n",
        )
        assert code == 0, err
        assert self.transport.writes == [SETS]
        assert self.transport.description == "My note\n"
        assert "11–20 из" in out
        assert out.count("1–10 из") >= 3
        assert out.count("Упражнения не найдены.") == 1
        assert "Жим штанги лёжа (BENCH_PRESS/BARBELL_BENCH_PRESS)" in out
        expected = deepcopy(original)
        for i in (0, 2):
            expected[i]["exercises"] = [
                {"category": "BENCH_PRESS", "name": "BARBELL_BENCH_PRESS", "probability": 100.0},
            ]
        expected[2].update(repetitionCount=11, weight=32500)
        assert self.transport.rows == expected
        path = self.root / "edit.csv"
        assert self.cli("export", "2026-12-02", "2026-12-02", path)[0] == 0
        assert "2026-12-02,42,Strength workout,2,Barbell Bench Press,11,32.5,24.25" in path.read_text("utf-8-sig")
        backup, = self.backups()
        assert self.cli("restore", backup, answers="restore\n")[0] == 0
        assert self.transport.rows == original

    @pytest.mark.parametrize(("language", "selection", "labels", "note"), [
        ("en", "", ("My machine exercise", "My machine exercise"), "sets 4, 5"),
        ("ru", "4 SQUAT/LEG_PRESS\n1\n", ("Leg Press", "My machine exercise"), "подходы 5"),
        ("en", "4-5 SQUAT/LEG_PRESS\n1\n", ("Leg Press", "Leg Press"), None),
    ])
    def test_edit_keeps_only_unreassigned_labels_in_export_and_note(self, language, selection, labels, note):
        code, _, err = self.cli("--lang", language, "review", ID, "--program", EXAMPLE, answers="save\n")
        assert code == 0, err
        before_note = self.transport.description
        before_backups = set(self.backups())
        code, _, err = self.cli("edit", ID, answers=f"measure 4 12\n{selection}save\n")
        assert code == 0, err

        path = self.root / "edit-reviewed.csv"
        assert self.cli("export", "2026-12-02", "2026-12-02", path)[0] == 0
        with path.open(encoding="utf-8-sig", newline="") as file:
            exported = list(csv.DictReader(file))
        assert {row["program"] for row in exported} == {"Lower A"}
        assert tuple(row["exercise"] for row in exported[3:]) == labels
        assert exported[3]["reps"] == "12"
        expected = "My note\n"
        if note is not None:
            expected += f"\n\n[garmin-train]\nMy machine exercise — {note}\n[/garmin-train]"
        assert self.transport.description == expected
        backup, = set(self.backups()) - before_backups
        assert self.cli("restore", backup, answers="restore\n")[0] == 0
        assert self.transport.description == before_note

    @pytest.mark.parametrize("scenario", ["existing journal", "fresh journal", "no set ids", "note removed"])
    def test_note_only_label_never_supplies_a_weight_for_the_retained_garmin_code(self, scenario, monkeypatch):
        actual_code = ("SQUAT", "BARBELL_BACK_SQUAT")
        for row in self.transport.rows[::2]:
            row.update(exercises=[{"category": actual_code[0], "name": actual_code[1]}], weight=150000)
        self.transport.activities[0]["activityType"] = {"typeKey": "strength_training"}
        day = date(2026, 12, 2)
        program = self.root / "hack.txt"
        program.write_text("# Machine day\nHack squat — 5 [garmin=-]\n", encoding="utf-8")

        code, _, err = self.cli("review", ID, "--program", program, answers="save\n")
        assert code == 0, err
        root = self.root
        if scenario in ("fresh journal", "no set ids"):
            root = self.root / "fresh"
            monkeypatch.setenv("GARMIN_TRAIN_HOME", str(root))
            if scenario == "no set ids":
                for row in self.transport.rows[::2]:
                    del row["messageIndex"], row["startTime"]
        else:
            if scenario == "note removed":
                self.transport.description = "My note\n"
            code, _, err = self.cli("edit", ID, answers="measure 1 11\nsave\n")
            assert code == 0, err
        code, _, err = self.cli("sync", day, day)
        assert code == 0, err
        if scenario == "no set ids":
            code, _, err = self.cli("sync", day, day)
            assert code == 0, err
        expected_program = "Strength workout" if root != self.root else "Machine day"
        assert files.read_workout(root, ID)["program"] == expected_program

        barbell, machine = recommend(root, [
            Exercise("Barbell Back Squat", 5, actual_code),
            Exercise("Hack squat", 5, None),
        ], today=day)
        assert barbell.weight_kg is None
        assert machine.weight_kg == 150

    @pytest.mark.parametrize(("change", "expected"), [
        ("code", "Leg Press"),
        ("identity", "Goblet Squat"),
        ("legacy", "Goblet Squat"),
    ])
    def test_edit_does_not_reuse_labels_that_no_longer_match_garmin(self, change, expected):
        program = self.root / "custom.toml"
        program.write_text(EXAMPLE.read_text(encoding="utf-8").replace(
            'garmin = "SQUAT/GOBLET_SQUAT"', 'name = "My squat"\ngarmin = "SQUAT/GOBLET_SQUAT"',
        ), encoding="utf-8")
        code, _, err = self.cli("review", ID, "--program", program, answers="save\n")
        assert code == 0, err
        if change == "code":
            self.transport.rows[2]["exercises"][0]["name"] = "LEG_PRESS"
        elif change == "identity":
            self.transport.rows[2]["startTime"] = "2026-12-01T21:00:03.0"
        else:
            prior = files.read_workout(self.root, ID)
            del prior["label_keys"], prior["revision"]
            files.save_workout(self.root, ID, prior)
        code, _, err = self.cli("edit", ID, answers="measure 1 12\nsave\n")
        assert code == 0, err

        path = self.root / "edit-reviewed.csv"
        assert self.cli("export", "2026-12-02", "2026-12-02", path)[0] == 0
        with path.open(encoding="utf-8-sig", newline="") as file:
            exported = list(csv.DictReader(file))
        assert (exported[1]["program"], exported[1]["exercise"]) == ("Lower A", expected)
        if change != "legacy":
            assert exported[0]["exercise"] == "My squat"
            assert exported[3]["exercise"] == "My machine exercise"


    def test_edit_shows_catalog_and_saved_aliases_and_selects_their_codes(self):
        files.save_aliases(self.root, {"присед с гирей у груди": "SQUAT/GOBLET_SQUAT"})
        code, out, err = self.cli(
            "--lang", "ru", "edit", ID,
            answers="1\n/Приседания в гакк-тренажёре\n1\n2 присде с гирей у груди\n1\nsave\n",
        )
        assert code == 0, err
        assert "Приседания (SQUAT) — Приседания в гакк-тренажёре" in out
        assert "Гоблет-присед (SQUAT/GOBLET_SQUAT) — присед с гирей у груди" in out
        assert self.transport.rows[0]["exercises"] == [{"category": "SQUAT", "name": None, "probability": 100.0}]
        assert self.transport.rows[2]["exercises"] == [
            {"category": "SQUAT", "name": "GOBLET_SQUAT", "probability": 100.0},
        ]

    @pytest.mark.parametrize(("selection", "numbers"), [
        ("1-3", (1, 2, 3)),
        ("1, 2, 3", (1, 2, 3)),
        ("1,3-4", (1, 3, 4)),
    ])
    def test_edit_updates_exercise_and_measurements_for_multiple_sets(self, selection, numbers):
        code, _, err = self.cli(
            "edit", ID, answers=f"{selection} SQUAT/GOBLET_SQUAT\n1\nmeasure {selection} 10 22,5\nsave\n",
        )
        assert code == 0, err
        assert not err
        expected = recorded_rows(5)
        for number in numbers:
            expected[2 * (number - 1)].update(
                exercises=[{"category": "SQUAT", "name": "GOBLET_SQUAT", "probability": 100.0}],
                repetitionCount=10, weight=22500,
            )
        assert self.transport.rows == expected
        assert self.transport.writes == [SETS]

    @pytest.mark.parametrize(("finish", "exit_code"), [("q\n", 0), ("", 1)])
    def test_edit_keeps_changes_local_until_save(self, finish, exit_code):
        code, out, err = self.cli("edit", ID, answers=f"1 SQUAT/GOBLET_SQUAT\n1\n{finish}")
        assert code == exit_code, err
        assert "Goblet Squat" in out
        assert self.transport.rows == recorded_rows(5)
        assert not self.transport.writes
        assert not self.backups()

    def test_edit_rejects_invalid_ranges_and_measurements_without_writing(self):
        code, out, err = self.cli(
            "edit", ID, answers="2-1\n6\n1,,3\nmeasure 1, 6 10 25\nmeasure 1 8 NaN\n1\n11\nb\nsave\n",
        )
        assert code == 0, err
        assert "Invalid set number or range: 2-1" in err
        assert "Invalid set number or range: 6" in err
        assert "Invalid set number or range: 1,,3" in err
        assert "Invalid set number or range: 1, 6" in err
        assert "Weight must be between" in err
        assert "Choose an exercise number on this page" in err
        assert "No changes to save." in out
        assert not self.transport.writes
        assert not self.backups()

    @pytest.mark.parametrize("lang", ["en", "ru"])
    @pytest.mark.parametrize("command", ["edit", "review"])
    def test_unknown_exercise_renders_in_the_editor_but_stays_blank_in_csv(self, lang, command):
        self.transport.rows[0]["exercises"] = []
        args, answers = ("--lang", lang, command, ID), "measure 1 11\nsave\n"
        if command == "review":
            args += ("--program", EXAMPLE)
            answers = "1 0 11\nsave\n"
        code, out, err = self.cli(*args, answers=answers)
        assert code == 0, err
        assert ("Неизвестно" if lang == "ru" else "Unknown") in out
        path = self.root / "unknown.csv"
        assert self.cli("export", "2026-12-02", "2026-12-02", path)[0] == 0
        with path.open(encoding="utf-8-sig", newline="") as file:
            assert next(csv.DictReader(file))["exercise"] == ""

    def test_preview_and_cancel_never_save(self):
        code, out, _ = self.cli("review", ID, "--program", EXAMPLE, "--preview")
        assert code == 0
        assert "Set 2: UNKNOWN → Goblet Squat" in out
        assert "Set 4: UNKNOWN → My machine exercise" in out
        assert self.cli("review", ID, "--program", EXAMPLE, answers="1 0 8 20\nq\n")[0] == 0
        assert not self.transport.writes
        assert not self.backups()

    def test_toml_code_or_name_and_per_set_measurements(self):
        path = self.root / "program.toml"
        path.write_text(
            'name = "Lower A"\n'
            '[[exercises]]\ngarmin = "SQUAT/GOBLET_SQUAT"\nsets = 3\n'
            'reps = [12, 10, 8]\nweight_kg = [20, 22.5, 25]\n'
            '[[exercises]]\nname = "Barbell Bench Press"\nsets = 2\n'
            'reps = [".", 6]\nweight_kg = [0, "-"]\n',
            encoding="utf-8",
        )
        self.transport.rows[8]["weight"] = 50000
        original = deepcopy(self.transport.rows)
        args = ("review", ID, "--program", path)
        code, out, err = self.cli(*args, "--preview")
        assert code == 0, err
        assert "Goblet Squat × 3 (SQUAT/GOBLET_SQUAT)" in out
        assert "Barbell Bench Press × 2 (BENCH_PRESS/BARBELL_BENCH_PRESS)" in out
        assert "Set 1: UNKNOWN → Goblet Squat; reps 9 → 12, kg 27.5 → 20.0" in out
        assert "Set 5: UNKNOWN → Barbell Bench Press; reps 9 → 6, kg 50.0 → —" in out
        assert not self.transport.writes
        assert not self.backups()
        assert self.cli(*args, answers="q\n")[0] == 0
        assert self.transport.rows == original
        assert not self.backups()

        code, _, err = self.cli(*args, answers="2 1 11 .\nsave\n")
        assert code == 0, err
        for index, (rep, weight) in enumerate([(12, 20000), (11, 22500), (8, 25000), (9, 0), (6, -1)]):
            original[2 * index].update(
                repetitionCount=rep, weight=weight,
                exercises=[{"category": "SQUAT" if index < 3 else "BENCH_PRESS",
                            "name": "GOBLET_SQUAT" if index < 3 else "BARBELL_BENCH_PRESS", "probability": 100.0}],
            )
        assert self.transport.rows == original
        assert self.transport.writes == [SETS]

    @pytest.mark.parametrize(("edits", "reps"), [
        ("1 0\n", [9, 9, 9, 9, 9]),
        ("1 2\n4 1\n", [9, 12, 10, 8, 9]),
    ])
    def test_toml_measurements_follow_final_assignments_without_guessing(self, edits, reps):
        path = self.root / "program.toml"
        path.write_text(
            'name = "Lower A"\n[[exercises]]\nname = "Goblet Squat"\nsets = 3\nreps = [12, 10, 8]\n'
            '[[exercises]]\nname = "Barbell Bench Press"\nsets = 2\n',
            encoding="utf-8",
        )
        code, out, err = self.cli("review", ID, "--program", path, answers=edits + "save\n")
        assert code == 0, err
        assert "skipping planned reps and weight (2 sets assigned, 3 expected)" in out
        assert [row["repetitionCount"] for row in self.transport.rows[::2]] == reps

    @pytest.mark.parametrize(("fields", "message"), [
        ('reps = [12]\n', "reps must contain one value per set"),
        ('weight_kg = 22.5\n', "weight_kg must contain one value per set"),
        ('reps = [12, true]\n', "set 2: Reps must be an integer"),
        ('weight_kg = [22.5, nan]\n', "set 2: Weight must be between"),
        ('weight_kg = [22.5, 22.5555]\n', "set 2: Weight must be between"),
        ('weight_kgs = [22.5, 25]\n', "unknown TOML fields: weight_kgs"),
    ])
    def test_review_rejects_invalid_toml_measurements_before_connecting(self, fields, message):
        path = self.root / "bad.toml"
        path.write_text('name = "Lower"\n[[exercises]]\nname = "Goblet Squat"\nsets = 2\n' + fields, encoding="utf-8")
        with patch.object(handlers, "_connect", side_effect=AssertionError("Invalid TOML must not connect")):
            code, _, err = self.cli("review", ID, "--program", path, "--preview")
        assert code == 1 and message in err

    def test_save_export_and_restore_same_activity(self):
        original = deepcopy(self.transport.rows)
        code, out, err = self.cli("review", ID, "--program", EXAMPLE, answers="2 1 12 22,125\nsave\n")
        assert code == 0, err
        assert "Garmin confirmed the update" in out
        assert files.read_workout(self.root, ID) is not None
        assert (self.root / "training.sqlite3").is_file()
        assert not (files.PROGRAMS_DIR / "training.sqlite3").exists()
        assert self.transport.writes == [SETS, ACTIVITY]
        rows = self.transport.rows
        assert rows[1::2] == original[1::2]
        for key in ("startTime", "duration", "messageIndex", "wktStepIndex"):
            assert [row[key] for row in rows] == [row[key] for row in original]
        assert rows[0]["weight"] == 27500
        assert (rows[2]["repetitionCount"], rows[2]["weight"]) == (12, 22125)
        assert rows[4]["exercises"][0]["name"] == "GOBLET_SQUAT"
        assert rows[6:] == original[6:]
        assert self.transport.description == ("My note\n\n\n[garmin-train]\n"
            "My machine exercise — sets 4, 5\n[/garmin-train]")

        path = self.root / "out.csv"
        assert self.cli("export", "2026-12-01", "2026-12-01", path)[0] == 1
        assert not path.exists()
        assert self.cli("export", "2026-12-02", "2026-12-02", path)[0] == 0
        with path.open(encoding="utf-8-sig", newline="") as file:
            exported = list(csv.DictReader(file))
        assert [r["set"] for r in exported] == ["1", "2", "3", "4", "5"]
        assert (exported[1]["reps"], exported[1]["weight_kg"]) == ("12", "22.125")
        assert (exported[3]["exercise"], exported[3]["weight_kg"]) == ("My machine exercise", "")
        assert self.cli("export", "2026-12-02", "2026-12-02", path)[0] == 1

        backup, = self.backups()
        assert json.loads(backup.read_text())["before"]["sets"]["exerciseSets"] == original
        assert self.cli("restore", backup, answers="restore\n")[0] == 0
        assert self.transport.rows == original
        assert self.transport.description == "My note\n"
        assert files.read_workout(self.root, ID) is None
        assert self.cli("export", "2026-12-02", "2026-12-02", self.root / "restored.csv")[0] == 1

    @pytest.mark.parametrize("legacy", [False, True])
    def test_restore_refuses_to_replace_a_newer_csv_log_with_same_garmin_state(self, legacy):
        code, _, err = self.cli("review", ID, "--program", EXAMPLE, answers="save\n")
        assert code == 0, err
        older, = self.backups()
        if legacy:
            backup = files.read_json(older)
            del backup["revision"]
            older.write_text(json.dumps(backup), encoding="utf-8")
        self.transport.writes.clear()
        updated = self.root / "lower-b.toml"
        updated.write_text(EXAMPLE.read_text(encoding="utf-8").replace("Lower A", "Lower B"), encoding="utf-8")
        code, _, err = self.cli("review", ID, "--program", updated, answers="save\n")
        assert code == 0, err
        newer, = set(self.backups()) - {older}

        code, _, err = self.cli("restore", older, answers="restore\n")
        assert code == 1
        assert "local workout log does not match this backup" in err
        assert files.read_workout(self.root, ID)["program"] == "Lower B"
        assert self.cli("restore", newer, answers="restore\n")[0] == 0
        assert files.read_workout(self.root, ID)["program"] == "Lower A"
        assert not self.transport.writes

    def test_save_and_restore_refuse_to_write_while_another_command_holds_the_workout(self):
        assert self.cli("review", ID, "--program", EXAMPLE, answers="save\n")[0] == 0
        backup, = self.backups()
        self.transport.writes.clear()
        journal = files.read_workout(self.root, ID)
        with files.lock_workout(self.root, ID):
            for args, answers in (
                (("review", ID, "--program", EXAMPLE), "save\n"),
                (("edit", ID), "measure 1 11\nsave\n"),
                (("restore", backup), "restore\n"),
            ):
                code, _, err = self.cli(*args, answers=answers)
                assert code == 1 and "Another command is saving or restoring this workout" in err
        assert not self.transport.writes
        assert self.backups() == [backup]
        assert files.read_workout(self.root, ID) == journal
        assert self.cli("restore", backup, answers="restore\n")[0] == 0

    def test_save_refuses_to_replace_a_journal_changed_before_acquiring_the_lock(self):
        assert self.cli("review", ID, "--program", EXAMPLE, answers="save\n")[0] == 0
        self.transport.writes.clear()
        newer = files.read_workout(self.root, ID) | {"program": "Newer log", "revision": "newer"}
        read_workout = files.read_workout
        replaced = False

        def read_with_concurrent_save(root, activity_id):
            nonlocal replaced
            prior = read_workout(root, activity_id)
            if not replaced:
                replaced = True
                files.save_workout(root, activity_id, newer)
            return prior

        with patch.object(files, "read_workout", side_effect=read_with_concurrent_save):
            code, _, err = self.cli("review", ID, "--program", EXAMPLE, answers="save\n")
        assert code == 1 and "local workout log changed" in err
        assert files.read_workout(self.root, ID) == newer
        assert not self.transport.writes
        assert len(self.backups()) == 1

    def test_review_refuses_to_save_over_a_journal_changed_during_preview(self):
        args = ("review", ID, "--program", EXAMPLE)
        assert self.cli(*args, answers="save\n")[0] == 0
        self.transport.writes.clear()
        newer = self.root / "newer.toml"
        newer.write_text(EXAMPLE.read_text(encoding="utf-8").replace("Lower A", "Lower B"), encoding="utf-8")
        real_input = input

        def save_newer_then_save(_):
            with patch("builtins.input", real_input):
                code, _, err = self.cli("review", ID, "--program", newer, answers="save\n")
            assert code == 0, err
            return "save"

        with patch("builtins.input", save_newer_then_save):
            code, _, err = self.cli(*args)
        assert code == 1 and "local workout log changed" in err
        assert files.read_workout(self.root, ID)["program"] == "Lower B"
        assert not self.transport.writes
        assert len(self.backups()) == 2

    @pytest.mark.parametrize("damage", ["prior", "prior_row", "sets", "measurement"])
    def test_restore_rejects_corrupt_backup_without_touching_garmin_or_log(self, damage):
        assert self.cli("review", ID, "--program", EXAMPLE, answers="save\n")[0] == 0
        assert self.cli("review", ID, "--program", EXAMPLE, answers="save\n")[0] == 0
        journal = files.read_workout(self.root, ID)
        backups = [(path, files.read_json(path)) for path in self.backups()]
        (path, backup), = [item for item in backups if item[1]["revision"] == journal["revision"]]
        if damage == "prior":
            backup["prior"] = []
        elif damage == "prior_row":
            backup["prior"]["sets"][0][1] = None
        elif damage == "sets":
            backup["before"]["sets"]["exerciseSets"] = [None]
        else:
            backup["before"]["sets"]["exerciseSets"][0]["repetitionCount"] = "eight"
        path.write_text(json.dumps(backup), encoding="utf-8")
        self.transport.writes.clear()
        code, out, err = self.cli("restore", path, answers="restore\n")
        assert code == 1 and "Invalid workout data in the backup" in err
        assert "Type restore" not in out
        assert not self.transport.writes
        assert files.read_workout(self.root, ID) == journal

    @pytest.mark.parametrize("changed_set", [0, 6])
    def test_restore_does_not_overwrite_new_exercise_probabilities(self, changed_set):
        original = deepcopy(self.transport.rows)
        assert self.cli("review", ID, "--program", EXAMPLE, answers="save\n")[0] == 0
        backup, = self.backups()
        self.transport.rows[changed_set]["exercises"][0]["probability"] = 95
        self.transport.writes.clear()
        code, _, err = self.cli("restore", backup, answers="restore\n")
        if changed_set == 0:
            assert code == 1 and "Restoring could overwrite those changes" in err
            assert not self.transport.writes
        else:
            assert code == 0, err
            original[changed_set]["exercises"][0]["probability"] = 95
            assert self.transport.rows == original
            assert files.read_workout(self.root, ID) is None

    def test_restore_refuses_when_only_the_most_likely_exercise_changed(self):
        candidates = [
            {"category": "SQUAT", "name": "GOBLET_SQUAT", "probability": 80},
            {"category": "SQUAT", "name": "LEG_PRESS", "probability": 20},
        ]
        self.transport.rows[6]["exercises"] = candidates
        assert self.cli("review", ID, "--program", EXAMPLE, answers="save\n")[0] == 0
        backup, = self.backups()
        self.transport.writes.clear()
        current = self.transport.rows[6]["exercises"]
        current[0]["probability"], current[1]["probability"] = 20, 80
        code, _, err = self.cli("restore", backup, answers="restore\n")
        assert code == 1 and "Restoring could overwrite those changes" in err
        assert self.transport.rows[6]["exercises"][1]["probability"] == 80
        assert not self.transport.writes

    def test_save_does_not_archive_when_readback_changed_the_most_likely_exercise(self):
        self.transport.rows[6]["exercises"] = [
            {"category": "SQUAT", "name": "GOBLET_SQUAT", "probability": 80},
            {"category": "SQUAT", "name": "LEG_PRESS", "probability": 20},
        ]
        put = self.transport.api.client.put

        def put_with_changed_label(host, url, **kwargs):
            put(host, url, **kwargs)
            if url == SETS:
                self.transport.rows[6]["exercises"][0]["probability"] = 10

        with patch.object(self.transport.api.client, "put", side_effect=put_with_changed_label):
            code, _, err = self.cli("review", ID, "--program", EXAMPLE, answers="save\n")
        assert code == 1 and "did not confirm the changes" in err
        assert files.read_workout(self.root, ID) is None
        assert len(self.backups()) == 1

    def test_review_escapes_controls_in_preview_without_changing_saved_labels(self):
        path = self.root / "controls.toml"
        path.write_text('name = "Lower\\u001b body"\n[[exercises]]\n'
                        'name = "Goblet\\t\\u009b Squat"\nsets = 5\ngarmin = "SQUAT/GOBLET_SQUAT"\n',
                        encoding="utf-8")
        code, out, err = self.cli("review", ID, "--program", path, answers="save\n")
        assert code == 0, err
        assert r"Lower\x1b body" in out
        assert r"Goblet\t\x9b Squat" in out
        assert not any(control in out for control in ("\x1b", "\x9b", "\t"))
        journal = files.read_workout(self.root, ID)
        assert journal["program"] == "Lower\x1b body"
        assert journal["sets"][0][1] == "Goblet\t\x9b Squat"

    def test_count_mismatch_requires_assignment_and_keeps_actual_slots(self):
        self.transport = GarminTransport(self.root, count=2)
        code, out, err = self.cli("review", ID, "--program", EXAMPLE, answers="save\n2 1 . NaN\n2 1 - 0\n1 0\nsave\n")
        assert code == 0, err
        assert "Sets cannot be matched unambiguously" in out
        assert "Set 1: choose an exercise" in err
        assert "Weight must be between" in err
        one, rest, two = self.transport.rows
        assert (one["exercises"][0]["category"], rest["setType"]) == ("UNKNOWN", "REST")
        assert (two["repetitionCount"], two["weight"]) == (None, 0)
        assert self.transport.writes == [SETS]

    def test_concurrent_edit_refuses_to_overwrite(self):
        commands = iter(("measure 1 10", "save"))

        def change_and_save(_):
            command = next(commands)
            if command == "save":
                self.transport.rows[0]["repetitionCount"] = 10
            return command

        with patch("builtins.input", change_and_save):
            code, out, err = self.cli("edit", ID)
        assert code == 1
        assert "changed during preview" in err
        assert not self.transport.writes
        assert self.transport.rows[0]["repetitionCount"] == 10
        assert not self.backups()
        assert "Backup:" not in out
        assert "Restore with:" not in err

    def test_readback_difference_not_archived(self):
        self.transport.corrupt_weight = True
        code, _, err = self.cli("review", ID, "--program", EXAMPLE, answers="save\n")
        assert code == 1
        assert "did not confirm the changes" in err
        assert files.read_workout(self.root, ID) is None
        assert len(self.backups()) == 1

    def test_partial_write_can_be_restored_but_new_edits_are_not_overwritten(self):
        original = deepcopy(self.transport.rows)
        self.transport.fail_note = True
        code, _, err = self.cli("review", ID, "--program", EXAMPLE, answers="save\n")
        assert code == 1
        assert "Could not save the note" in err
        assert self.transport.rows != original
        assert self.transport.description == "My note\n"
        backup, = self.backups()
        self.transport.description = "New note"
        code, _, err = self.cli("restore", backup, answers="restore\n")
        assert code == 1
        assert "Restoring could overwrite those changes" in err
        self.transport.description = "My note\n"
        assert self.cli("restore", backup, answers="restore\n")[0] == 0
        assert self.transport.rows == original

    def test_review_latest_with_pasted_program_changes_measurements_only_on_explicit_edit(self):
        original = deepcopy(self.transport.rows)
        text = ("# Upper A\n"
                "1. Barbell Bench Press — 3×8 at 60 kg\n\n"
                "- Goblet Squat — 2 sets of 15 at 50 kg\n"
                ".\n")
        code, out, err = self.cli("review", "latest", answers=text + "2 1 12 22.5\nsave\n")
        assert code == 0, err
        assert f"Selected workout: 2026-12-02 · Strength workout ({ID})" in out
        assert self.transport.activity_queries == [
            {"start": "0", "limit": "1", "activityType": "fitness_equipment", "activitySubType": "strength_training"},
        ]
        actual, expected = self.transport.rows, deepcopy(original)
        for row, label in zip(expected[::2], [
            ("BENCH_PRESS", "BARBELL_BENCH_PRESS"),
            ("BENCH_PRESS", "BARBELL_BENCH_PRESS"),
            ("BENCH_PRESS", "BARBELL_BENCH_PRESS"),
            ("SQUAT", "GOBLET_SQUAT"),
            ("SQUAT", "GOBLET_SQUAT"),
        ], strict=True):
            row["exercises"] = [{"category": label[0], "name": label[1], "probability": 100.0}]
        expected[2]["repetitionCount"], expected[2]["weight"] = 12, 22500
        assert actual == expected
        assert self.transport.writes == [SETS]

        exported = self.root / "latest.csv"
        assert self.cli("export", "2026-12-02", "2026-12-02", exported)[0] == 0
        with exported.open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))
        assert (rows[0]["program"], rows[0]["exercise"], rows[0]["reps"], rows[0]["weight_kg"]) == (
            "Upper A", "Barbell Bench Press", "9", "27.5",
        )
        assert (rows[1]["reps"], rows[1]["weight_kg"]) == ("12", "22.5")

    @pytest.mark.parametrize("use_toml", [False, True])
    def test_review_can_resolve_an_unmapped_exercise_in_either_format(self, use_toml):
        name = "Жим гантелей на наклонной скамье"
        text = f"{name}\n.\n"
        args, program_input = ("review", ID), text
        if use_toml:
            path = self.root / "program.toml"
            path.write_text(f'name = "Upper"\n[[exercises]]\nname = "{name}"\nsets = 5\n', encoding="utf-8")
            args, program_input = ("review", ID, "--program", path), ""

        code, out, err = self.cli(*args, "--preview", answers=program_input)
        assert code == 0, err
        assert "note only; Garmin code unchanged" in out
        assert not self.transport.writes
        code, _, err = self.cli(*args, answers=program_input + "code 1 BENCH_PRESS/INCLINE_DUMBBELL_BENCH_PRESS\nsave\n")
        assert code == 0, err
        assert [row["exercises"][0]["name"] for row in self.transport.rows[::2]] == ["INCLINE_DUMBBELL_BENCH_PRESS"] * 5
        code, out, err = self.cli("review", ID, "--preview", answers=text)
        assert code == 0, err
        assert "BENCH_PRESS/INCLINE_DUMBBELL_BENCH_PRESS" in out

    def test_review_code_changes_only_the_selected_exercise_with_a_shared_name(self):
        path = self.root / "program.toml"
        path.write_text(
            'name = "Legs"\n'
            '[[exercises]]\nname = "Squat"\nsets = 2\ngarmin = "SQUAT/GOBLET_SQUAT"\n'
            '[[exercises]]\nname = "Squat"\nsets = 3\ngarmin = "SQUAT/LEG_PRESS"\n',
            encoding="utf-8",
        )
        code, _, err = self.cli("review", ID, "--program", path, answers="code 1 SQUAT/BARBELL_HACK_SQUAT\nsave\n")
        assert code == 0, err
        assert [row["exercises"][0]["name"] for row in self.transport.rows[::2]] == (
            ["BARBELL_HACK_SQUAT"] * 2 + ["LEG_PRESS"] * 3
        )

    def test_review_keeps_aliases_learned_in_two_open_editors(self):
        other = GarminTransport(self.root, activity_id=ID + 1)
        real_input = input
        answers = iter(("First lift", ".", "code 1 SQUAT/GOBLET_SQUAT", "save"))

        def save_other_before_saving(*_):
            answer = next(answers)
            if answer == "save":
                with (patch("builtins.input", real_input),
                      patch.object(handlers, "_connect", return_value=garmin.GarminRepository(other.api))):
                    code, _, err = self.cli("review", ID + 1, answers="Second lift\n.\ncode 1 SQUAT/LEG_PRESS\nsave\n")
                assert code == 0, err
            return answer

        with patch("builtins.input", save_other_before_saving):
            code, _, err = self.cli("review", ID)
        assert code == 0, err
        assert files.read_aliases(self.root) == {"first lift": "SQUAT/GOBLET_SQUAT", "second lift": "SQUAT/LEG_PRESS"}

    def test_review_uncounted_program_requires_assignment_when_not_unique(self):
        self.transport = GarminTransport(self.root, count=3)
        text = "Goblet Squat\nClose-Grip Barbell Bench Press\n.\n"
        code, out, err = self.cli("review", "latest", answers=text + "save\n1 1\n2 0\n3 2\nsave\n")
        assert code == 0, err
        assert "Sets cannot be matched unambiguously" in out
        assert "Set 1: choose an exercise" in err
        assert [row["exercises"][0]["category"] for row in self.transport.rows[::2]] == ["SQUAT", "UNKNOWN", "BENCH_PRESS"]

    def test_review_rejects_empty_program_and_exits_if_no_strength_activities(self):
        code, _, err = self.cli("review", "latest", answers="\n.\n")
        assert code == 1
        assert "The program is empty" in err
        self.transport.activities = []
        code, out, err = self.cli("review", "latest")
        assert code == 0, err
        assert "No strength workouts found" in out
        assert not self.transport.writes

    def test_review_parses_16_numbered_sets_without_touching_measurements(self):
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
        code, _, err = self.cli("review", "latest", answers=text + "save\n")
        assert code == 0, err
        expected = ([("WARM_UP", None)] + [("PULL_UP", "LAT_PULLDOWN")] * 4
                    + [("ROW", "T_BAR_ROW")] * 3 + [("ROW", "SEATED_CABLE_ROW")] * 3
                    + [None] * 3 + [("HYPEREXTENSION", None)] * 2)
        for row, target in zip(original[::2], expected, strict=True):
            if target:
                row["exercises"] = [{"category": target[0], "name": target[1], "probability": 100.0}]
        assert self.transport.rows == original
        assert "тяга в хаммере на себя по очередно — sets 12, 13, 14" in self.transport.description

    def test_review_leg_day_corrects_exercises_without_changing_measurements(self):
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
        code, _, err = self.cli("review", "latest", answers=text)
        assert code == 0, err
        assert self.transport.rows == expected
        assert self.transport.writes == [SETS]

    def test_programs_and_unknown_program_do_not_connect_to_garmin(self):
        with patch.object(handlers, "_connect", side_effect=AssertionError("This command does not need Garmin")):
            code, out, err = self.cli("programs")
            assert code == 0, err
            assert out.splitlines() == ["legs", "pull"]
            code, _, err = self.cli("review", "latest", "--program", "../pull", "--preview")
            assert code == 1
            assert "Program '../pull' not found" in err
            code, _, err = self.cli("review", ID, "--program", files.PROGRAMS_DIR / "missing.txt", "--preview")
            assert code == 1
            assert "missing.txt" in err

    @pytest.mark.parametrize("name", ["upper.toml", "upper.txt"])
    def test_programs_lists_a_usable_path_when_the_name_looks_like_a_file(self, monkeypatch, name):
        saved = files.PROGRAMS_DIR / f"{name}.txt"
        saved.write_text("# Saved program\nGoblet Squat — 5 sets\n", encoding="utf-8")
        monkeypatch.chdir(self.root)
        (self.root / name).write_text("Not the listed program", encoding="utf-8")
        code, out, err = self.cli("programs")
        assert code == 0, err
        path = next(line for line in out.splitlines() if line.endswith(f"{name}.txt"))
        code, out, err = self.cli("review", ID, "--program", path, "--preview")
        assert code == 0, err
        assert "→ Saved program" in out

    def test_review_latest_with_a_saved_program_loads_preview_and_saves_exact_exercise_name(self):
        code, out, err = self.cli("review", "latest", "--program", "legs", "--preview")
        assert code == 0, err
        assert "Set 5: UNKNOWN → Weighted Leg Curl" in out
        assert not self.transport.writes

        code, _, err = self.cli("review", "latest", "--program", "pull", answers="save\n")
        assert code == 0, err
        assert self.transport.writes == [SETS]
        data = files.read_workout(self.root, ID)
        assert data["program"] == "Pull"
        for row, log in zip(self.transport.rows[::2], data["sets"], strict=True):
            assert row["exercises"][0]["name"] == "WEIGHTED_ROW"
            assert log[1] == "Weighted Row"

    @pytest.mark.parametrize("program", ["pull", "programs/pull.txt"])
    def test_review_saved_text_program_targets_selected_workout(self, monkeypatch, program):
        monkeypatch.chdir(files.PROGRAMS_DIR.parent)
        self.transport.activities[0]["activityId"] = ID + 1

        code, out, err = self.cli("review", ID, "--program", program, "--preview")
        assert code == 0, err
        assert f"({ID}) → Pull" in out
        assert "Set 5: UNKNOWN → Weighted Row" in out
        assert not self.transport.writes
        assert not self.backups()

        expected = deepcopy(self.transport.rows)
        for row in expected[::2]:
            row["exercises"] = [{"category": "ROW", "name": "WEIGHTED_ROW", "probability": 100.0}]
        code, _, err = self.cli("review", ID, "--program", program, answers="save\n")
        assert code == 0, err
        assert self.transport.rows == expected
        assert self.transport.writes == [SETS]
        assert not self.transport.activity_queries

    def test_review_saved_program_does_not_guess_when_workout_has_an_extra_set(self):
        self.transport = GarminTransport(self.root, count=6)
        code, out, err = self.cli("review", "latest", "--program", "legs", answers="save\nq\n")
        assert code == 0, err
        assert "Set 6: UNKNOWN → ?" in out
        assert "Set 1: choose an exercise" in err
        assert not self.transport.writes

    @pytest.mark.parametrize(("text", "error"), [
        ("2 Goblet Squat\n", "write a single set number"),
        ("1–3 Goblet Squat\n3, 5 Lat Pull-down\n", "Set 3 is listed more than once"),
        ("1–6 Goblet Squat\n", "Set 6 does not exist"),
        ("5–1 Goblet Squat\n", "Invalid set number or range"),
        ("1–2–3 Goblet Squat\n", "Invalid set number or range"),
        ("1–3 Goblet Squat\nLat Pull-down\n", "Specify set numbers on every line"),
        ("5. Goblet Squat\nLeg Press — 4 sets\n", "Do not mix recorded set numbers with set counts"),
        ("1–2 Goblet Squat — 2 sets\n", "Do not mix recorded set numbers with set counts"),
        ("1. Goblet Squat\nLeg Press\n", "Specify set numbers on every line"),
    ])
    def test_review_rejects_invalid_numbered_programs(self, text, error):
        code, _, err = self.cli("review", "latest", answers=text + ".\nsave\n")
        assert code == 1
        assert error in err
        assert not self.transport.writes

    def test_review_numbered_gap_requires_explicit_choice(self):
        text = "1, 3–5 Goblet Squat\n.\n"
        code, out, err = self.cli("review", "latest", answers=text + "save\n2 0\nsave\n")
        assert code == 0, err
        assert "Set 2: UNKNOWN → ?" in out
        assert "Set 2: choose an exercise" in err
        assert [row["exercises"][0]["category"] for row in self.transport.rows[::2]] == ["SQUAT", "UNKNOWN", "SQUAT", "SQUAT", "SQUAT"]
