from collections.abc import Callable, Mapping
from datetime import date
from pathlib import Path
from typing import cast

from pydantic import ValidationError

from garmin_train.errors import ConflictError, InputError, StorageError
from garmin_train.models.activity import (
    ACTIVE_SET,
    ActivityState,
    ExerciseSet,
    RecordedExercise,
)
from garmin_train.models.backup import Backup
from garmin_train.services.ports import ActivityEditor, EditJournal
from garmin_train.services.workouts.edits import (
    check_current,
    check_saved,
    read_edit_activity,
    write_changes,
)
from garmin_train.services.workouts.workouts import exercise_code, kg, snapshot_values


def _exercise_values(row: ExerciseSet) -> list[RecordedExercise]:
    return [exercise | {"name": exercise_code(exercise)[1]} for exercise in row.get("exercises") or []]


_RESTORE_FIELDS: tuple[tuple[str, Callable[[ExerciseSet], object]], ...] = (
    ("repetitionCount", lambda item: item.get("repetitionCount")),
    ("weight", lambda item: kg(item.get("weight"))),
    ("exercises", _exercise_values),
)


def _restore_set(row: ExerciseSet, original: ExerciseSet, changed: ExerciseSet, conflict: str) -> ExerciseSet:
    restored = row
    for field, comparable in _RESTORE_FIELDS:
        old, new = comparable(original), comparable(changed)
        if old == new:
            continue
        actual = comparable(row)
        if actual == old:
            continue
        if actual != new:
            raise ConflictError(conflict)
        if restored is row:
            restored = row.copy()
        original_fields: Mapping[str, object] = original
        restored_fields = cast("dict[str, object]", restored)
        if field in original_fields:
            restored_fields[field] = original_fields[field]
        else:
            restored_fields.pop(field, None)
    return restored


def _restore_state(
    current: ActivityState, before: ActivityState, after: ActivityState, conflict: str
) -> ActivityState:
    sets = current["sets"]
    rows = [
        _restore_set(row, original, changed, conflict)
        for row, original, changed in zip(
            sets["exerciseSets"],
            before["sets"]["exerciseSets"],
            after["sets"]["exerciseSets"],
            strict=True,
        )
    ]
    return {
        "sets": sets | {"exerciseSets": rows},
        "description": before["description"],
    }


def restore(
    repository: ActivityEditor,
    journal: EditJournal,
    backup_path: Path,
    *,
    confirmed_activity_id: int | None = None,
    confirm: Callable[[str, date, int], bool] | None = None,
) -> bool:
    try:
        data = journal.read_backup(backup_path)
    except ValueError as exc:
        raise InputError("Invalid workout data in the backup.") from exc
    try:
        backup = Backup.model_validate(data, strict=True, extra="allow")
    except ValidationError as exc:
        if any(error["loc"] == ("activity_id",) for error in exc.errors(include_input=False)):
            raise InputError("Invalid activity ID in the backup.") from None
        raise InputError("Invalid workout data in the backup.") from None
    activity_id, before, after = backup.activity_id, backup.before, backup.after
    prior, revision = backup.prior, backup.revision
    if confirmed_activity_id is not None and activity_id != confirmed_activity_id:
        raise InputError("Invalid activity ID in the backup.")
    before_values, after_values = snapshot_values(before), snapshot_values(after)
    # An edit cannot insert, remove or reorder recorded sets.
    if [row[:5] for row in before_values] != [row[:5] for row in after_values] or not any(
        row[0] == ACTIVE_SET for row in before_values
    ):
        raise InputError("Invalid workout data in the backup.")
    title, day, current = read_edit_activity(repository, activity_id)
    conflict = "The workout changed after this update. Restoring could overwrite those changes."
    if snapshot_values(current) not in (before_values, after_values) or current["description"] not in (
        before["description"],
        after["description"],
    ):
        raise ConflictError(conflict)
    restored = _restore_state(current, before, after, conflict)
    log = journal.read(activity_id)
    log_error = "The local workout log does not match this backup. Restoring could overwrite newer changes."
    if log != prior and (revision is None or log is None or log.get("revision") != revision):
        raise ConflictError(log_error)
    if confirmed_activity_id is None and (confirm is None or not confirm(title, day, activity_id)):
        return False
    with journal.lock(activity_id):
        if journal.read(activity_id) != log:
            raise ConflictError(log_error)
        _, _, latest = read_edit_activity(repository, activity_id)
        check_current(latest, current)
        write_changes(repository, activity_id, current, restored)
        _, _, saved = read_edit_activity(repository, activity_id)
        check_saved(saved, restored)
        storage_errors: tuple[type[Exception], ...] = (StorageError, OSError, *journal.errors)
        try:
            journal.save(activity_id, prior)
        except storage_errors as exc:
            raise StorageError("Garmin confirmed the restore, but the local journal could not be updated.") from exc
    return True
