import csv
import errno
import json
import os
import sys
import tempfile
import tomllib
from collections.abc import Iterable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from functools import cache
from pathlib import Path
from typing import IO

from pydantic import TypeAdapter, ValidationError

from garmin_train.errors import ConflictError, InputError, StorageError
from garmin_train.models.activity import ActivityState
from garmin_train.models.workout import WorkoutLog
from garmin_train.repository.constants import storage

_ALIASES = TypeAdapter(dict[str, str])

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


def program_template_paths() -> dict[str, Path]:
    return {path.name: path for path in sorted(storage.PROGRAMS_DIR.glob("*"))
            if path.suffix.lower() in (".txt", ".toml") and path.is_file()}


def _program_files() -> dict[str, Path]:
    return {path.stem: path for path in program_template_paths().values() if path.suffix == ".txt"}


def list_programs() -> Iterator[str | Path]:
    return (path if Path(name).suffix.lower() in (".txt", ".toml") else name
            for name, path in _program_files().items())


def read_saved_program(name: str) -> str:
    path = _program_files().get(name)
    if path is None:
        raise InputError("Program {name!r} not found. Run programs to list saved programs.", name=name)
    return read_text_program(path)


def read_text_program(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def read_toml(path: Path) -> dict[str, object]:
    with path.open("rb") as file:
        return tomllib.load(file)


def write_program(path: Path, text: str) -> None:
    with _new_file(path, "utf-8") as file:
        file.write(text)


@cache
def exercise_catalog() -> dict[str, dict[str, str]]:
    with storage.CATALOG_PATH.open(encoding="utf-8", newline="") as file:
        return {row["code"]: row for row in csv.DictReader(file, delimiter="\t")}


def read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def _save_json(directory: Path, value: object, prefix: str, target: Path | None = None) -> Path:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, prefix=prefix,
                                         suffix=".json" if target is None else ".tmp", delete=False) as file:
            temporary = Path(file.name)
            json.dump(value, file, ensure_ascii=False, indent=2, allow_nan=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        if target is None:
            target, temporary = temporary, None
        else:
            temporary.replace(target)
        return target
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_json(path: Path, value: object) -> None:
    _save_json(path.parent, value, path.stem + "-", path)


def read_settings[T](path: Path, schema: TypeAdapter[T], default: T) -> T:
    try:
        return schema.validate_json(path.read_bytes(), strict=True) if path.is_file() else default
    except FileNotFoundError:
        return default
    except (OSError, ValidationError):
        raise StorageError() from None


def validate_settings[T](schema: TypeAdapter[T], data: object) -> T:
    try:
        return schema.validate_python(data, strict=True)
    except ValidationError:
        raise StorageError() from None


def read_aliases(root: Path) -> dict[str, str]:
    return read_settings(root / "aliases.json", _ALIASES, {})


def save_aliases(root: Path, updates: dict[str, str]) -> None:
    with file_lock(root / ".aliases.lock"):
        aliases = read_aliases(root) | validate_settings(_ALIASES, updates)
        write_json(root / "aliases.json", aliases)


def lock_workout(root: Path, activity_id: int) -> AbstractContextManager[None]:
    return file_lock(root / "workouts" / f".{activity_id}.lock",
                 "Another command is saving or restoring this workout. Try again when it finishes.")


@contextmanager
def file_lock(path: Path, busy: str | None = None) -> Iterator[None]:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Keep the lock file so another process always locks the same inode.
    with path.open("a+b") as lock:
        try:
            if sys.platform == "win32":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK if busy is None else msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_EX if busy is None else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if busy is None or exc.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            raise ConflictError(busy) from exc
        yield


def backup_workout(
    root: Path, activity_id: int, before: ActivityState, after: ActivityState, prior: WorkoutLog | None, revision: str
) -> Path:
    backup = {"activity_id": activity_id, "before": before, "after": after, "prior": prior, "revision": revision}
    return _save_json(root / "backups", backup, f"{activity_id}-")


@contextmanager
def _new_file(path: Path, encoding: str) -> Iterator[IO[str]]:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding=encoding, newline="",
                                         dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            yield file
            file.flush()
            os.fsync(file.fileno())
        # Publish only the complete file, without replacing a concurrently created destination.
        os.link(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink()


def write_csv(path: Path, rows: Iterable[Sequence[object]]) -> None:
    with _new_file(path, "utf-8-sig") as file:
        csv.writer(file).writerows(rows)
