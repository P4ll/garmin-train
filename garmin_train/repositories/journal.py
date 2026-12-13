import os
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from shlex import quote
from sqlite3 import Error as SQLiteError
from typing import cast

from garmin_train.domain.activity import ActivityState
from garmin_train.domain.workout import WorkoutLog
from garmin_train.i18n import terminal_text
from garmin_train.repositories import files


def _shell_path(path: Path) -> str:
    absolute = str(path.absolute())
    if absolute == terminal_text(absolute):
        return quote(absolute)
    # Encode terminal controls without putting them in the copyable command.
    if absolute.endswith("\n"):
        # Only the home directory can end in a newline, which substitution would strip.
        absolute += "/."
    octets = "".join(f"\\0{byte:03o}" for byte in os.fsencode(absolute))
    return f"\"$(printf '%b' '{octets}')\""


@dataclass(frozen=True)
class Journal:
    root: Path
    errors = (SQLiteError,)

    def lock(self, activity_id: int) -> AbstractContextManager[None]:
        return files.lock_workout(self.root, activity_id)

    def read(self, activity_id: int) -> WorkoutLog | None:
        return files.read_workout(self.root, activity_id)

    def save(self, activity_id: int, log: WorkoutLog | None) -> None:
        files.save_workout(self.root, activity_id, log)

    def backup(
        self, activity_id: int, before: ActivityState, after: ActivityState, prior: WorkoutLog | None, revision: str
    ) -> Path:
        return files.backup_workout(self.root, activity_id, before, after, prior, revision)

    def backup_paths(self) -> dict[str, Path]:
        folder = self.root / "backups"
        return {path.name: path for path in folder.glob("*-*.json") if not path.is_symlink() and path.is_file()}

    def backup_summaries(self, paths: dict[str, Path]) -> list[tuple[str, datetime, str, str]]:
        backups = []
        names = {
            str(ident): title for ident, _, title in files.workout_summaries(self.root, date.min, date.max)
        }
        for name, path in paths.items():
            ident = name.partition("-")[0]
            if not ident.isdecimal() or len(ident) > 19 or int(ident) >= 2**63:
                continue
            changed = datetime.fromtimestamp(path.stat().st_mtime)
            backups.append((name, changed, ident, names.get(ident, "Тренировка")))
        backups.sort(key=lambda item: item[1], reverse=True)
        return backups

    def restore_command(self, backup: Path) -> str:
        return f"GARMIN_TRAIN_HOME={_shell_path(self.root)} uv run app.py restore {_shell_path(backup)}"

    def save_aliases(self, updates: dict[str, str]) -> None:
        files.save_aliases(self.root, updates)

    def read_aliases(self) -> dict[str, str]:
        return files.read_aliases(self.root)

    def _saved_steps(self) -> dict[str, dict[str, float]]:
        path = self.root / "coach-steps.json"
        return cast(dict[str, dict[str, float]], files.read_json(path)) if path.is_file() else {}

    def weight_steps(self, program: str) -> dict[str, float]:
        return self._saved_steps().get(program, {})

    def save_weight_steps(self, program: str, weights: dict[str, float]) -> None:
        with files.file_lock(self.root / ".coach-steps.lock"):
            stored = self._saved_steps()
            stored[program] = weights
            files.write_json(self.root / "coach-steps.json", stored)

    def logs(self) -> list[WorkoutLog]:
        return list(files.workout_logs(self.root))

    def page(self, start: date, end: date, *, limit: int, offset: int) -> tuple[list[WorkoutLog], bool]:
        logs = files.journal_workouts(self.root, start, end, limit=limit + 1, offset=offset)
        return logs[:limit], len(logs) > limit

    @staticmethod
    def catalog() -> dict[str, dict[str, str]]:
        return files.exercise_catalog()

    @staticmethod
    def read_backup(path: Path) -> object:
        return files.read_json(path)
