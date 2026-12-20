from pathlib import Path

from pydantic import TypeAdapter

from garmin_train.models.preferences import Preferences, SyncStatus
from garmin_train.repository.filesystem import files

_PREFERENCES: TypeAdapter[Preferences] = TypeAdapter(Preferences)
_SYNC_STATUS: TypeAdapter[SyncStatus] = TypeAdapter(SyncStatus)


def preferences(root: Path) -> Preferences:
    return files.read_settings(root / "preferences.json", _PREFERENCES, Preferences())


def sync_status(root: Path) -> SyncStatus:
    return files.read_settings(root / "sync-status.json", _SYNC_STATUS, SyncStatus())


def save_preferences(root: Path, options: Preferences) -> None:
    files.write_json(root / "preferences.json", files.validate_settings(_PREFERENCES, options))


def save_sync_status(root: Path, status: SyncStatus) -> None:
    files.write_json(root / "sync-status.json", files.validate_settings(_SYNC_STATUS, status))


def clear_sync_status(root: Path) -> None:
    (root / "sync-status.json").unlink(missing_ok=True)
