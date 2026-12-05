import csv
import errno
import json
import os
import tempfile
import tomllib
from contextlib import contextmanager
from functools import cache
from pathlib import Path

from garmin_train.i18n import tr

if os.name == "nt":
    import msvcrt
else:
    import fcntl

PROJECT_DIR = Path(__file__).resolve().parents[2]
CATALOG_PATH = PROJECT_DIR / "exercises.tsv"
PROGRAMS_DIR = PROJECT_DIR / "programs"


def _program_files():
    return {path.stem: path for path in sorted(PROGRAMS_DIR.glob("*.txt")) if path.is_file()}


def list_programs():
    return (path if Path(name).suffix.lower() in (".txt", ".toml") else name
            for name, path in _program_files().items())


def read_saved_program(name):
    path = _program_files().get(name)
    if path is None:
        raise ValueError(tr("Program {name!r} not found. Run programs to list saved programs.", name=name))
    return read_text_program(path)


def read_text_program(path):
    return path.read_text(encoding="utf-8")


def read_toml(path):
    with path.open("rb") as file:
        return tomllib.load(file)


def write_program(path, text):
    with _new_file(path, "utf-8") as file:
        file.write(text)


@cache
def exercise_catalog():
    with CATALOG_PATH.open(encoding="utf-8", newline="") as file:
        return {row["code"]: row for row in csv.DictReader(file, delimiter="\t")}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _save_json(directory, value, prefix, target=None):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    content = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, prefix=prefix,
                                     suffix=".json" if target is None else ".tmp", delete=False) as file:
        file.write(content + "\n")
        file.flush()
        os.fsync(file.fileno())
    path = Path(file.name)
    if target is not None:
        path.replace(target)
        return target
    return path


def read_aliases(root):
    path = root / "aliases.json"
    return read_json(path) if path.is_file() else {}


def save_aliases(root, updates):
    with _lock(root / ".aliases.lock"):
        aliases = read_aliases(root) | updates
        _save_json(root, aliases, "aliases-", root / "aliases.json")


def lock_workout(root, activity_id):
    return _lock(root / "workouts" / f".{activity_id}.lock",
                 "Another command is saving or restoring this workout. Try again when it finishes.")


@contextmanager
def _lock(path, busy=None):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Keep the lock file so another process always locks the same inode.
    with path.open("a+b") as lock:
        try:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK if busy is None else msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_EX if busy is None else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if busy is None or exc.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            raise ValueError(tr(busy)) from exc
        yield


def read_workout(root, activity_id):
    journal = root / "workouts" / f"{activity_id}.json"
    return read_json(journal) if journal.is_file() else None


def backup_workout(root, activity_id, before, after, prior, revision):
    backup = {"activity_id": activity_id, "before": before, "after": after, "prior": prior, "revision": revision}
    return _save_json(root / "backups", backup, f"{activity_id}-")


def save_workout(root, activity_id, log):
    journal = root / "workouts" / f"{activity_id}.json"
    if log is None:
        journal.unlink(missing_ok=True)
    else:
        _save_json(journal.parent, log, f"{activity_id}-", journal)


def workout_logs(root):
    for path in (root / "workouts").glob("*.json"):
        yield read_json(path)


@contextmanager
def _new_file(path, encoding):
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


def write_csv(path, rows):
    with _new_file(path, "utf-8-sig") as file:
        csv.writer(file).writerows(rows)
