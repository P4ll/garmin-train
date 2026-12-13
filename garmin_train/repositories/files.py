import csv
import errno
import json
import os
import sqlite3
import stat
import tempfile
import tomllib
from contextlib import closing, contextmanager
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


def program_template_paths():
    return {path.name: path for path in sorted(PROGRAMS_DIR.glob("*"))
            if path.suffix.lower() in (".txt", ".toml") and path.is_file()}


def _program_files():
    return {path.stem: path for path in program_template_paths().values() if path.suffix == ".txt"}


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


def write_json(path, value):
    _save_json(path.parent, value, path.stem + "-", path)


def read_aliases(root):
    path = root / "aliases.json"
    return read_json(path) if path.is_file() else {}


def save_aliases(root, updates):
    with _lock(root / ".aliases.lock"):
        aliases = read_aliases(root) | updates
        write_json(root / "aliases.json", aliases)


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


@contextmanager
def training_database(root):
    """Open a private training database and commit or roll back one transaction."""
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / "training.sqlite3"
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        try:
            # Publish a closed file; closing a raw descriptor on an active DB can release SQLite's locks.
            with _new_file(path, "utf-8"):
                pass
        except FileExistsError:
            pass
        mode = path.lstat().st_mode
    if not stat.S_ISREG(mode):
        raise OSError(tr("The training database must be a regular file."))
    if os.name != "nt" and stat.S_IMODE(mode) != 0o600:
        path.chmod(0o600, follow_symlinks=False)
    with closing(sqlite3.connect(path, timeout=30)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        with db:
            # Serialize migration and read-modify-write transactions before taking a snapshot.
            db.execute("BEGIN IMMEDIATE")
            _migrate_workouts(db, root)
            yield db


def _migrate_workouts(db, root):
    db.execute("CREATE TABLE IF NOT EXISTS storage_migrations (name TEXT PRIMARY KEY)")
    migration = "workout-json-v1"
    if db.execute("SELECT 1 FROM storage_migrations WHERE name = ?", (migration,)).fetchone():
        return
    db.execute("""CREATE TABLE workouts (
        activity_id INTEGER PRIMARY KEY,
        date TEXT NOT NULL,
        details TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE workout_sets (
        activity_id INTEGER NOT NULL REFERENCES workouts(activity_id) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        payload TEXT NOT NULL,
        PRIMARY KEY (activity_id, position)
    )""")
    for path in sorted((root / "workouts").glob("*.json")):
        log = read_json(path)
        activity_id = log.get("activity_id") if isinstance(log, dict) else None
        if type(activity_id) is not int or str(activity_id) != path.stem:
            raise ValueError(tr("Invalid activity ID in workout journal: {name}", name=path.name))
        _write_workout(db, activity_id, log)
    db.execute("INSERT INTO storage_migrations (name) VALUES (?)", (migration,))


def _write_workout(db, activity_id, log):
    date, sets = log["date"], log["sets"]
    if (type(log["activity_id"]) is not int or log["activity_id"] != activity_id
            or not isinstance(date, str) or not isinstance(sets, list)):
        raise ValueError(tr("Invalid workout log"))
    details = {key: value for key, value in log.items() if key not in ("activity_id", "date", "sets")}
    db.execute("""INSERT INTO workouts (activity_id, date, details) VALUES (?, ?, ?)
        ON CONFLICT (activity_id) DO UPDATE SET date = excluded.date, details = excluded.details""",
               (activity_id, date, json.dumps(details, allow_nan=False)))
    db.execute("DELETE FROM workout_sets WHERE activity_id = ?", (activity_id,))
    db.executemany("INSERT INTO workout_sets (activity_id, position, payload) VALUES (?, ?, ?)",
                   ((activity_id, position, json.dumps(row, allow_nan=False)) for position, row in enumerate(sets)))


def _read_workouts(db, activity_id=None):
    where, params = ("", ()) if activity_id is None else (" WHERE activity_id = ?", (activity_id,))
    logs = {
        ident: {"activity_id": ident, "date": day, "sets": []} | json.loads(details)
        for ident, day, details in db.execute("SELECT activity_id, date, details FROM workouts" + where, params)
    }
    for ident, payload in db.execute(
        "SELECT activity_id, payload FROM workout_sets" + where + " ORDER BY activity_id, position", params,
    ):
        logs[ident]["sets"].append(json.loads(payload))
    return logs


def read_workout(root, activity_id):
    with training_database(root) as db:
        return _read_workouts(db, activity_id).get(activity_id)


def backup_workout(root, activity_id, before, after, prior, revision):
    backup = {"activity_id": activity_id, "before": before, "after": after, "prior": prior, "revision": revision}
    return _save_json(root / "backups", backup, f"{activity_id}-")


def save_workout(root, activity_id, log):
    with training_database(root) as db:
        if log is None:
            db.execute("DELETE FROM workouts WHERE activity_id = ?", (activity_id,))
        else:
            _write_workout(db, activity_id, log)


def workout_logs(root):
    with training_database(root) as db:
        logs = _read_workouts(db)
    yield from logs.values()


def workout_summaries(root, start, end):
    with training_database(root) as db:
        rows = db.execute(
            "SELECT activity_id, date, details FROM workouts WHERE date BETWEEN ? AND ? ORDER BY date, activity_id",
            (start.isoformat(), end.isoformat()),
        )
        return [(ident, day, json.loads(details)["program"]) for ident, day, details in rows]


def workout_page(root, start, end, *, limit, offset):
    """Read a bounded page of workouts, newest first, from one snapshot."""
    with training_database(root) as db:
        ids = db.execute(
            """SELECT activity_id FROM workouts WHERE date BETWEEN ? AND ?
               ORDER BY date DESC, activity_id DESC LIMIT ? OFFSET ?""",
            (start.isoformat(), end.isoformat(), limit + 1, offset),
        ).fetchall()
        return [_read_workouts(db, ident)[ident] for (ident,) in ids[:limit]], len(ids) > limit


def journal_workouts(root, start, end, *, search="", limit=-1, offset=0):
    with training_database(root) as db:
        clause = ""
        params = [start.isoformat(), end.isoformat()]
        if search:
            def fold(text):
                return str(text or "").casefold().replace("ё", "е")

            db.create_function("journal_fold", 1, fold, deterministic=True)
            clause = """AND (instr(journal_fold(json_extract(details, '$.program')), ?) OR EXISTS (
                SELECT 1 FROM workout_sets
                WHERE activity_id = workouts.activity_id AND instr(journal_fold(json_extract(payload, '$[1]')), ?)
            ))"""
            query = fold(search)
            params.extend((query, query))
        rows = db.execute(
            f"""SELECT page.activity_id, page.date, page.details, sets.payload
                FROM (SELECT activity_id, date, details FROM workouts WHERE date BETWEEN ? AND ? {clause}
                      ORDER BY date DESC, activity_id DESC LIMIT ? OFFSET ?) AS page
                LEFT JOIN workout_sets AS sets ON sets.activity_id = page.activity_id
                ORDER BY page.date DESC, page.activity_id DESC, sets.position""",
            (*params, limit, offset),
        )
        logs = {}
        for ident, day, details, payload in rows:
            if ident not in logs:
                logs[ident] = {"activity_id": ident, "date": day, "sets": []} | json.loads(details)
            if payload is not None:
                logs[ident]["sets"].append(json.loads(payload))
        return list(logs.values())


def previous_workout(root, log):
    if not (program := log.get("program")):
        return None
    with training_database(root) as db:
        return db.execute(
            """SELECT activity_id, date, (SELECT count(*) FROM workout_sets WHERE activity_id = workouts.activity_id)
               FROM workouts WHERE (date, activity_id) < (?, ?) AND json_extract(details, '$.program') = ?
               ORDER BY date DESC, activity_id DESC LIMIT 1""",
            (log["date"], log["activity_id"], program),
        ).fetchone()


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
