from datetime import date

from garmin_train.application.edits import (
    check_current,
    check_saved,
    validated_set_values,
    write_changes,
)
from garmin_train.application.ports import ActivityEditor, EditJournal
from garmin_train.domain.activity import (
    exercise_code,
    kg,
    number_or_none,
    snapshot_values,
)
from garmin_train.domain.constants.activity import ACTIVE_SET
from garmin_train.i18n import tr


def _validate_prior(prior, activity_id):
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
    if "label_keys" in prior:
        keys = prior["label_keys"]
        if (
            not isinstance(keys, list)
            or len(keys) != len(prior["sets"])
            or any(
                key is not None
                and (
                    not isinstance(key, list)
                    or len(key) != 4
                    or any(type(part) not in (int, str, type(None)) for part in key)
                )
                for key in keys
            )
        ):
            raise ValueError("Invalid workout log labels")
    if "note_only" in prior and (
        not isinstance(prior["note_only"], list)
        or any(type(number) is not int for number in prior["note_only"])
    ):
        raise ValueError("Invalid note-only workout labels")
    if "program_from_garmin" in prior and type(prior["program_from_garmin"]) is not bool:
        raise ValueError("Invalid workout program source")


def _backup_values(state):
    if not isinstance(state["description"], str):
        raise ValueError("Invalid workout snapshot")
    return validated_set_values(state)


def _validate_backup(backup):
    activity_id = backup.get("activity_id") if isinstance(backup, dict) else None
    if type(activity_id) is not int or activity_id < 1:
        raise ValueError(tr("Invalid activity ID in the backup."))
    try:
        before, after, prior = backup["before"], backup["after"], backup["prior"]
        revision = backup.get("revision")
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
        raise ValueError(tr("Invalid workout data in the backup.")) from exc
    return activity_id, before, after, prior, revision, before_values, after_values


def _exercise_values(row):
    return [exercise | {"name": exercise_code(exercise)[1]} for exercise in row.get("exercises") or []]


def _restore_state(current, before, after, conflict):
    sets = current["sets"]
    rows = []
    fields = (
        ("repetitionCount", lambda item: item.get("repetitionCount")),
        ("weight", lambda item: kg(item.get("weight"))),
        ("exercises", _exercise_values),
    )
    for row, original, changed in zip(
        sets["exerciseSets"],
        before["sets"]["exerciseSets"],
        after["sets"]["exerciseSets"],
        strict=True,
    ):
        restored = row
        for field, comparable in fields:
            old, new = comparable(original), comparable(changed)
            if old == new:
                continue
            actual = comparable(row)
            if actual == old:
                continue
            if actual != new:
                raise ValueError(tr(conflict))
            if restored is row:
                restored = row.copy()
            if field in original:
                restored[field] = original[field]
            else:
                restored.pop(field, None)
        rows.append(restored)
    return {"sets": sets | {"exerciseSets": rows}, "description": before["description"]}


def restore(
    repository: ActivityEditor, journal: EditJournal, backup_path, *, confirmed_activity_id=None, confirm=None
):
    backup = journal.read_backup(backup_path)
    activity_id, before, after, prior, revision, before_values, after_values = _validate_backup(backup)
    if confirmed_activity_id is not None and activity_id != confirmed_activity_id:
        raise ValueError(tr("Invalid activity ID in the backup."))
    title, day, current = repository.read_activity(activity_id)
    conflict = "The workout changed after this update. Restoring could overwrite those changes."
    if snapshot_values(current) not in (before_values, after_values) or current["description"] not in (
        before["description"],
        after["description"],
    ):
        raise ValueError(tr(conflict))
    restored = _restore_state(current, before, after, conflict)
    log = journal.read(activity_id)
    log_error = "The local workout log does not match this backup. Restoring could overwrite newer changes."
    if log != prior and (revision is None or log is None or log.get("revision") != revision):
        raise ValueError(tr(log_error))
    if confirmed_activity_id is None and (confirm is None or not confirm(title, day, activity_id)):
        return False
    with journal.lock(activity_id):
        if journal.read(activity_id) != log:
            raise ValueError(tr(log_error))
        _, _, latest = repository.read_activity(activity_id)
        check_current(latest, current)
        write_changes(repository, activity_id, current, restored)
        _, _, saved = repository.read_activity(activity_id)
        check_saved(saved, restored)
        journal.save(activity_id, prior)
    return True
