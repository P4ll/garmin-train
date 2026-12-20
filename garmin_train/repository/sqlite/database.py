import os
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from garmin_train.i18n import tr
from garmin_train.repository.sqlite import migrations


def _database_path(root: Path) -> Path:
    path = root / "training.sqlite3"
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=root, delete_on_close=False) as temp:
            # Publish a closed file without replacing a concurrently initialized database.
            temp.close()
            try:
                os.link(temp.name, path)
            except FileExistsError:
                pass
        mode = path.lstat().st_mode
    if not stat.S_ISREG(mode):
        raise OSError(tr("The training database must be a regular file."))
    if os.name != "nt" and stat.S_IMODE(mode) != 0o600:
        path.chmod(0o600, follow_symlinks=False)
    return path


@contextmanager
def _connect(path: Path) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(path, timeout=30)) as db:
        db.execute("pragma foreign_keys = on")
        if migrations.schema_version(db) < len(migrations.MIGRATIONS):
            with db:
                db.execute("begin immediate")
                # Another process may already have upgraded while we waited for the lock.
                migrations.upgrade(db, path.parent)
        yield db


@contextmanager
def read_transaction(root: Path) -> Iterator[sqlite3.Connection]:
    """Read one consistent snapshot without reserving the writer lock."""
    with _connect(_database_path(root)) as db, db:
        db.execute("pragma query_only = on")
        db.execute("begin")
        yield db


@contextmanager
def write_transaction(root: Path) -> Iterator[sqlite3.Connection]:
    """Reserve the writer lock before reading; commit on success, roll back on error."""
    with _connect(_database_path(root)) as db, db:
        db.execute("begin immediate")
        yield db


@contextmanager
def database_backup(root: Path) -> Iterator[Path]:
    path = _database_path(root)
    with NamedTemporaryFile(dir=root, suffix=".sqlite3", delete_on_close=False) as temp:
        temp.close()
        with _connect(path) as source, closing(sqlite3.connect(temp.name)) as target:
            source.backup(target)
        yield Path(temp.name)
