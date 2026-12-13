from pathlib import Path
from typing import TypedDict, cast

from garmin_train.repositories import files


class Preferences(TypedDict, total=False):
    auto: bool
    pounds: bool
    theme: str


class SyncStatus(TypedDict, total=False):
    attempt: float
    error: str
    success: str
    period: str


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
