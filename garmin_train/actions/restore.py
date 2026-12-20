from collections.abc import Callable, Mapping
from datetime import date
from pathlib import Path
from typing import cast

from garmin_train.actions.edits import (
    check_current,
    check_saved,
    read_edit_activity,
    validated_set_values,
    write_changes,
)
from garmin_train.actions.ports import ActivityEditor, EditJournal
from garmin_train.domain.activity import (
    ActivityState,
    ExerciseSet,
    RecordedExercise,
    SnapshotRow,
    exercise_code,
    kg,
    number_or_none,
    snapshot_values,
)
from garmin_train.domain.constants.activity import ACTIVE_SET
from garmin_train.domain.workout import WorkoutLog
from garmin_train.errors import ConflictError, InputError, StorageError


def _validate_labels(prior: WorkoutLog) -> None:
    if "label_keys" in prior:
        keys = prior["label_keys"]
        if not isinstance(keys, list) or len(keys) != len(prior["sets"]):
            raise ValueError("Invalid workout log labels")
        for key in keys:
            if key is None:
                continue
            if (
                not isinstance(key, list)
                or len(key) != 4
                or any(type(part) not in (int, str, type(None)) for part in key)
            ):
                raise ValueError("Invalid workout log labels")
    if "note_only" in prior and (
        not isinstance(prior["note_only"], list)
        or any(type(number) is not int for number in prior["note_only"])
    ):
        raise ValueError("Invalid note-only workout labels")


def _validate_prior(prior: WorkoutLog | None, activity_id: int) -> None:
    if prior is None:
        return
    if (
        type(prior["activity_id"]) is not int
        or prior["activity_id"] != activity_id
        or not isinstance(prior["program"], str)
        or not isinstance(prior["sets"], list)
    ):
        raise ValueError("Invalid workout log")
    date.fromisoformat(prior["date"])
    for number, name, reps, weight, duration in prior["sets"]:
        if (
            type(number) is not int
            or not isinstance(name, str)
            or not all(map(number_or_none, (reps, weight, duration)))
        ):
            raise ValueError("Invalid workout log row")
    _validate_labels(prior)
    if "program_from_garmin" in prior and type(prior["program_from_garmin"]) is not bool:
        raise ValueError("Invalid workout program source")


def _backup_values(state: ActivityState) -> list[SnapshotRow]:
    if not isinstance(state["description"], str):
        raise ValueError("Invalid workout snapshot")
    return validated_set_values(state)


def _validate_backup(
    backup: object,
) -> tuple[int, ActivityState, ActivityState, WorkoutLog | None, str | None, list[SnapshotRow], list[SnapshotRow]]:
    data = cast("Mapping[str, object]", backup)
    activity_id = data.get("activity_id") if isinstance(backup, dict) else None
    if type(activity_id) is not int or activity_id < 1:
        raise InputError("Invalid activity ID in the backup.")
    try:
        before = cast("ActivityState", data["before"])
        after = cast("ActivityState", data["after"])
        prior = cast("WorkoutLog | None", data["prior"])
        revision = data.get("revision")
        if revision is not None and not isinstance(revision, str):
            raise ValueError("Invalid backup revision")
        before_values, after_values = _backup_values(before), _backup_values(after)
        # Edits never add, remove, or move recorded sets.
        if [row[:5] for row in before_values] != [row[:5] for row in after_values] or not any(
            row[0] == ACTIVE_SET for row in before_values
        ):
            raise ValueError("Invalid recorded sets")
        _validate_prior(prior, activity_id)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise InputError("Invalid workout data in the backup.") from exc
    return activity_id, before, after, prior, revision, before_values, after_values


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
        backup = journal.read_backup(backup_path)
    except ValueError as exc:
        raise InputError("Invalid workout data in the backup.") from exc
    activity_id, before, after, prior, revision, before_values, after_values = _validate_backup(backup)
    if confirmed_activity_id is not None and activity_id != confirmed_activity_id:
        raise InputError("Invalid activity ID in the backup.")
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
