import json
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
from sqlite3 import Error as SQLiteError
from typing import Annotated

from pydantic import Field, FiniteFloat, TypeAdapter

from garmin_train.models.activity import ActivityState
from garmin_train.models.coach import CoachPlan
from garmin_train.models.workout import WorkoutLog
from garmin_train.repository.filesystem import files
from garmin_train.repository.sqlite import workouts
from garmin_train.repository.sqlite.cycle import load_plan, save_plan
from garmin_train.repository.sqlite.database import read_transaction, write_transaction

type _Steps = dict[str, Annotated[FiniteFloat, Field(gt=0)]]
_STEPS = TypeAdapter(_Steps)
_COACH_STEPS = TypeAdapter(dict[str, _Steps])


def _fingerprint(value: object) -> str:
    return sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def _effort_keys(log: WorkoutLog) -> Iterator[tuple[int, str]]:
    sets = log["sets"]
    keys = [tuple(key) if key else None for key in log.get("label_keys", ())]
    key_counts = Counter(keys)
    number_counts = Counter(row[0] for row in sets)
    context = None
    for position, row in enumerate(sets):
        number = row[0]
        if type(number) is not int or number < 1 or number_counts[number] != 1:
            continue
        key = keys[position] if position < len(keys) else None
        if key and key_counts[key] == 1:
            yield number, _fingerprint((log["activity_id"], log["date"], key, row[1:]))
        else:
            # Without a stable key, a renumbered or replaced set can look identical.
            if context is None:
                context = _fingerprint((log["activity_id"], log["date"], sets, keys))
            yield number, _fingerprint((context, position))


def _effort_version(number: int, key: str, rir: float | None) -> str:
    return _fingerprint((number, key, rir))


@dataclass(frozen=True)
class Journal:
    root: Path
    errors = (SQLiteError,)

    def lock(self, activity_id: int) -> AbstractContextManager[None]:
        return files.lock_workout(self.root, activity_id)

    def read(self, activity_id: int) -> WorkoutLog | None:
        with read_transaction(self.root) as db:
            return workouts.read_workout(db, activity_id)

    def save(self, activity_id: int, log: WorkoutLog | None) -> None:
        with write_transaction(self.root) as db:
            workouts.save_workout(db, activity_id, log)

    def rename(self, activity_id: int, name: str, *, from_garmin: bool) -> None:
        # A backup made before the rename must not silently restore the old name.
        patch = {"program": name, "program_from_garmin": True if from_garmin else None, "revision": None}
        with write_transaction(self.root) as db:
            db.execute(
                "update workouts set details = json_patch(details, ?) where activity_id = ?",
                (json.dumps(patch), activity_id),
            )

    def backup(
        self, activity_id: int, before: ActivityState, after: ActivityState, prior: WorkoutLog | None, revision: str
    ) -> Path:
        return files.backup_workout(self.root, activity_id, before, after, prior, revision)

    def backup_paths(self) -> dict[str, Path]:
        folder = self.root / "backups"
        return {path.name: path for path in folder.glob("*-*.json") if not path.is_symlink() and path.is_file()}

    def backup_summaries(self, paths: dict[str, Path]) -> list[tuple[str, datetime, str, str]]:
        backups = []
        with read_transaction(self.root) as db:
            names = {str(ident): title for ident, _, title in workouts.workout_summaries(db, date.min, date.max)}
        for name, path in paths.items():
            ident = name.partition("-")[0]
            if not ident.isdecimal() or len(ident) > 19 or int(ident) >= 2**63:
                continue
            changed = datetime.fromtimestamp(path.stat().st_mtime)
            backups.append((name, changed, ident, names.get(ident, "Тренировка")))
        backups.sort(key=lambda item: item[1], reverse=True)
        return backups

    def save_aliases(self, updates: dict[str, str]) -> None:
        files.save_aliases(self.root, updates)

    def read_aliases(self) -> dict[str, str]:
        return files.read_aliases(self.root)

    def _saved_steps(self) -> dict[str, dict[str, float]]:
        return files.read_settings(self.root / "coach-steps.json", _COACH_STEPS, {})

    def save_plan(self, program: str, plan: CoachPlan) -> None:
        save_plan(self.root, program, plan)

    def coach_plan(self, program: str) -> CoachPlan:
        return load_plan(self.root, program)

    def weight_steps(self, program: str) -> dict[str, float]:
        return self._saved_steps().get(program, {})

    def save_weight_steps(self, program: str, weights: dict[str, float]) -> None:
        with files.file_lock(self.root / ".coach-steps.lock"):
            stored = self._saved_steps()
            stored[program] = files.validate_settings(_STEPS, weights)
            files.write_json(self.root / "coach-steps.json", stored)

    def workout_summaries(self, start: date, end: date) -> list[tuple[int, str, str]]:
        with read_transaction(self.root) as db:
            return workouts.workout_summaries(db, start, end)

    def workouts(self, start: date, end: date) -> list[WorkoutLog]:
        with read_transaction(self.root) as db:
            return workouts.journal_workouts(db, start, end)

    def logs(self) -> list[WorkoutLog]:
        with read_transaction(self.root) as db:
            return list(workouts.read_workouts(db).values())

    def efforts(self, logs: Sequence[WorkoutLog]) -> dict[tuple[int, int], float]:
        ids = {log["activity_id"] for log in logs if log["sets"]}
        if not ids:
            return {}
        stored: dict[int, dict[str, float]] = {}
        with read_transaction(self.root) as db:
            for activity_id, key, rir in db.execute(
                "select activity_id, set_key, rir from set_effort where activity_id in (select value from json_each(?))",
                (json.dumps(list(ids)),),
            ):
                stored.setdefault(activity_id, {})[key] = rir
        result: dict[tuple[int, int], float] = {}
        for log in logs:
            activity_id = log["activity_id"]
            if ratings := stored.get(activity_id):
                for number, key in _effort_keys(log):
                    if key in ratings:
                        result[activity_id, number] = ratings[key]
        return result

    @staticmethod
    def effort_versions(log: WorkoutLog, efforts: Mapping[tuple[int, int], float]) -> dict[int, str]:
        return {
            number: _effort_version(number, key, efforts.get((log["activity_id"], number)))
            for number, key in _effort_keys(log)
        }

    def save_effort(self, activity_id: int, number: int, version: str, rir: float | None) -> bool:
        with write_transaction(self.root) as db:
            log = workouts.read_workout(db, activity_id)
            if log is None:
                return False
            key = next((key for candidate, key in _effort_keys(log) if candidate == number), None)
            if key is None:
                return False
            current = db.execute(
                "select rir from set_effort where activity_id = ? and set_key = ?", (activity_id, key)
            ).fetchone()
            if version != _effort_version(number, key, current[0] if current else None):
                return False
            if rir is None:
                db.execute("delete from set_effort where activity_id = ? and set_key = ?", (activity_id, key))
            else:
                db.execute("""insert into set_effort (activity_id, set_key, rir) values (?, ?, ?)
                    on conflict (activity_id, set_key) do update set rir = excluded.rir""", (activity_id, key, rir))
        return True

    def page(
        self, start: date, end: date, *, limit: int, offset: int, search: str = ""
    ) -> tuple[list[WorkoutLog], bool]:
        with read_transaction(self.root) as db:
            logs = workouts.journal_workouts(db, start, end, limit=limit + 1, offset=offset, search=search)
        has_more = len(logs) > limit
        if has_more:
            logs.pop()
        return logs, has_more

    @staticmethod
    def catalog() -> dict[str, dict[str, str]]:
        return files.exercise_catalog()

    @staticmethod
    def read_backup(path: Path) -> object:
        return files.read_json(path)
