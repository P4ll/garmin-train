from pathlib import Path
from typing import cast

from garmin_train.domain.preferences import Preferences, SyncStatus
from garmin_train.repositories import files


def preferences(root: Path) -> Preferences:
    path = root / "preferences.json"
    return cast(Preferences, files.read_json(path)) if path.is_file() else {}


def sync_status(root: Path) -> SyncStatus:
    path = root / "sync-status.json"
    return cast(SyncStatus, files.read_json(path)) if path.is_file() else {}


def save_preferences(root: Path, options: Preferences) -> None:
    files.write_json(root / "preferences.json", options)


def save_sync_status(root: Path, status: SyncStatus) -> None:
    files.write_json(root / "sync-status.json", status)


def clear_sync_status(root: Path) -> None:
    (root / "sync-status.json").unlink(missing_ok=True)
