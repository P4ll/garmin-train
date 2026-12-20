from dataclasses import dataclass
from hashlib import sha256
from json import dumps

from garmin_train.actions.ports import Journal
from garmin_train.actions.workspace import GarminAccess
from garmin_train.domain.workout import WorkoutLog
from garmin_train.errors import (
    ApplicationError,
    ConflictError,
    StorageError,
    UpstreamError,
)


@dataclass(frozen=True)
class RenamePreview:
    log: WorkoutLog
    current: str
    version: str


class RenameConflict(ConflictError):
    pass


class RenameFailed(UpstreamError):
    pass


class JournalUpdateFailed(StorageError):
    pass


def _rename_in_garmin(
    access: GarminAccess, log: WorkoutLog, activity_id: int, name: str, target: str, version: str | None
) -> RenamePreview | None:
    original = log.get("program", "")
    garmin = access.connect()
    read_errors: tuple[type[Exception], ...] = (UpstreamError, *access.errors)
    try:
        current = garmin.activity_name(activity_id)
    except read_errors:
        raise RenameFailed("Не удалось прочитать название в Garmin. Журнал не изменён.") from None
    fingerprint = sha256(dumps([activity_id, original, current, name]).encode()).hexdigest()
    if target == "garmin":
        return RenamePreview(log, current, fingerprint)
    if fingerprint != version:
        raise RenameConflict("Название изменилось после предпросмотра. Проверь тренировку заново.")
    if current != name:
        write_errors: tuple[type[Exception], ...] = (ApplicationError, *access.errors, ValueError)
        try:
            garmin.save_activity_name(activity_id, name)
            confirmed = garmin.activity_name(activity_id) == name
        except write_errors:
            confirmed = False
        if not confirmed:
            raise RenameFailed("Запись не подтверждена. Журнал не изменён. Проверь название в Garmin.")
    return None


def rename_workout(
    journal: Journal, access: GarminAccess, activity_id: int, name: str, target: str,
    original_name: str | None, version: str | None,
) -> RenamePreview | bool | None:
    with journal.lock(activity_id):
        log = journal.read(activity_id)
        if log is None:
            return None
        original = log.get("program", "")
        if original != original_name:
            raise RenameConflict("Название в журнале уже изменилось. Открой тренировку заново.")
        remote = target != "journal"
        if remote:
            preview = _rename_in_garmin(access, log, activity_id, name, target, version)
            if preview is not None:
                return preview
        if original != name:
            storage_errors: tuple[type[Exception], ...] = (StorageError, OSError, *journal.errors)
            try:
                journal.rename(activity_id, name, from_garmin=remote)
            except storage_errors:
                if remote:
                    raise JournalUpdateFailed(
                        "Название в Garmin подтверждено, но журнал не обновлён. Повтори локально."
                    ) from None
                raise
        return remote
