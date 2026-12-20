from collections.abc import Container, Iterable, Mapping
from datetime import date
from pathlib import Path
from typing import Protocol, cast
from uuid import uuid4

from garmin_train.actions.ports import ActivityEditor, EditJournal
from garmin_train.domain.activity import (
    ActivityState,
    ExerciseSet,
    SnapshotRow,
    kg,
    note_set_names,
    number_or_none,
    recorded_name,
    set_label_key,
    snapshot_values,
    without_note_sets,
)
from garmin_train.domain.catalog import Catalog
from garmin_train.domain.constants.activity import ACTIVE_SET
from garmin_train.domain.workout import StoredLabelKey, WorkoutLog, WorkoutSet
from garmin_train.errors import (
    ApplicationError,
    AuthenticationError,
    ConflictError,
    StorageError,
    UpstreamError,
)
from garmin_train.i18n import terminal_text, tr


class SaveReporter(Protocol):
    def __call__(self, message: str, /, *, error: bool = False, recovery: Path | None = None) -> None: ...


def check_current(latest: ActivityState, before: ActivityState) -> None:
    if (
        latest["sets"]["exerciseSets"] != before["sets"]["exerciseSets"]
        or latest["description"] != before["description"]
    ):
        raise ConflictError("The workout changed during preview. Open it again.")


def read_edit_activity(repository: ActivityEditor, activity_id: int) -> tuple[str, date, ActivityState]:
    errors: tuple[type[Exception], ...] = (OSError, *repository.errors)
    try:
        return repository.read_activity(activity_id)
    except errors as exc:
        raise UpstreamError("Could not read workout sets from Garmin.") from exc


def write_changes(
    repository: ActivityEditor, activity_id: int, before: ActivityState, after: ActivityState
) -> None:
    errors: tuple[type[Exception], ...] = (AuthenticationError, UpstreamError, OSError, *repository.errors)
    try:
        if before["sets"]["exerciseSets"] != after["sets"]["exerciseSets"]:
            repository.save_sets(activity_id, after["sets"])
        if before["description"] != after["description"]:
            repository.save_description(activity_id, after["description"])
    except errors as exc:
        raise UpstreamError("Could not save the changes in Garmin. Check the activity and the backup.") from exc


def check_saved(saved: ActivityState, after: ActivityState) -> None:
    error = "Garmin did not confirm the changes. Check the activity and the backup."
    try:
        matches = (
            snapshot_values(saved) == snapshot_values(after) and saved["description"] == after["description"]
        )
    except (AttributeError, ArithmeticError, KeyError, TypeError, ValueError) as exc:
        raise UpstreamError(error) from exc
    if not matches:
        raise UpstreamError(error)


def validated_set_values(state: ActivityState) -> list[SnapshotRow]:
    rows = state["sets"]["exerciseSets"]
    if not isinstance(rows, list):
        raise ValueError("Invalid workout snapshot")
    for row in rows:
        fields: Mapping[str, object] = row
        if not all(number_or_none(fields.get(field)) for field in ("repetitionCount", "weight")):
            raise ValueError("Invalid recorded measurements")
        exercises = row.get("exercises")
        if exercises is not None and (
            not isinstance(exercises, list)
            or any(
                any(
                    ex.get(field) is not None and not isinstance(ex[field], str)
                    for field in ("category", "name")
                )
                or not number_or_none(ex.get("probability"))
                for ex in cast("list[Mapping[str, object]]", exercises)
            )
        ):
            raise ValueError("Invalid recorded exercises")
    return snapshot_values(state)


def _recovery_status(actual: object, before: object, after: object) -> str:
    if actual == before:
        return tr("unchanged")
    if actual == after:
        return tr("confirmed")
    return tr("unknown")


def _report_recovery(
    backup: Path,
    actual: ActivityState | None,
    before: ActivityState,
    after: ActivityState,
    report: SaveReporter,
) -> None:
    sets = note = tr("unknown")
    if isinstance(actual, dict):
        try:
            sets = _recovery_status(
                validated_set_values(actual), validated_set_values(before), validated_set_values(after)
            )
        except (AttributeError, ArithmeticError, KeyError, TypeError, ValueError):
            pass
        note = _recovery_status(actual.get("description"), before["description"], after["description"])
    report(tr("Garmin readback — sets: {sets}; note: {note}.", sets=sets, note=note), error=True, recovery=backup)


def _workout_log(
    activity_id: int,
    actual: ActivityState,
    revision: str,
    day: date,
    program: str,
    names: Iterable[str],
    program_from_garmin: bool,
    retained_note_only: Container[int],
) -> WorkoutLog:
    rows = (row for row in actual["sets"]["exerciseSets"] if row["setType"] == ACTIVE_SET)
    note_names = note_set_names(actual["description"])
    sets: list[WorkoutSet] = []
    label_keys: list[StoredLabelKey | None] = []
    note_only: list[int] = []
    for number, (name, row) in enumerate(zip(names, rows, strict=True), 1):
        if note_names and (note_name := note_names.get(str(number))) is not None:
            name = note_name
            note_only.append(number)
        elif number in retained_note_only:
            note_only.append(number)
        sets.append([number, name, row.get("repetitionCount"), kg(row.get("weight")), row.get("duration")])
        label_keys.append(set_label_key(row))
    log: WorkoutLog = {
        "date": day.isoformat(),
        "program": program,
        "activity_id": activity_id,
        "sets": sets,
        "label_keys": label_keys,
        "revision": revision,
    }
    if note_names is not None or note_only:
        log["note_only"] = note_only
    if program_from_garmin:
        log["program_from_garmin"] = True
    return log


def _backup_current(
    repository: ActivityEditor, journal: EditJournal, activity_id: int,
    before: ActivityState, after: ActivityState, prior: WorkoutLog | None,
) -> tuple[str, Path]:
    if journal.read(activity_id) != prior:
        raise ConflictError("The local workout log changed during preview. Open the workout again.")
    _, _, latest = read_edit_activity(repository, activity_id)
    check_current(latest, before)
    revision = uuid4().hex
    return revision, journal.backup(activity_id, before, after, prior, revision)


def save_update(
    repository: ActivityEditor,
    journal: EditJournal,
    activity_id: int,
    before: ActivityState,
    after: ActivityState,
    *,
    day: date,
    program: str,
    names: Iterable[str],
    prior: WorkoutLog | None,
    report: SaveReporter,
    alias_updates: dict[str, str] | None = None,
    program_from_garmin: bool = False,
    retained_note_only: Container[int] = (),
) -> None:
    storage_errors: tuple[type[Exception], ...] = (StorageError, OSError, *journal.errors)
    with journal.lock(activity_id):
        revision, backup = _backup_current(repository, journal, activity_id, before, after, prior)
        report(tr("Backup: {path}", path=terminal_text(backup)))
        actual = None
        writing = True
        try:
            write_changes(repository, activity_id, before, after)
            writing = False
            _, _, actual = read_edit_activity(repository, activity_id)
            check_saved(actual, after)
            log = _workout_log(
                activity_id, actual, revision, day, program, names, program_from_garmin, retained_note_only
            )
            try:
                journal.save(activity_id, log)
                if alias_updates:
                    journal.save_aliases(alias_updates)
            except storage_errors as exc:
                raise StorageError("Garmin confirmed the changes, but local data could not be saved.") from exc
        except (ApplicationError, ValueError, KeyError, KeyboardInterrupt):
            if writing:
                try:
                    _, _, actual = read_edit_activity(repository, activity_id)
                except (ApplicationError, ValueError, KeyError, KeyboardInterrupt):
                    pass
            _report_recovery(backup, actual, before, after, report)
            raise
    url = f"https://connect.garmin.com/modern/activity/{activity_id}"
    report(tr("Garmin confirmed the update: {url}", url=url))


def recorded_label(row: ExerciseSet, key: str, catalog: Catalog) -> str:
    code = recorded_name(row)
    entry = catalog.get(code)
    return entry[key] if entry else code


def _recorded_names(
    journal: EditJournal, prior: WorkoutLog | None, rows: list[ExerciseSet], active: list[int], relabelled: set[int]
) -> tuple[list[str], set[int]]:
    previous: dict[tuple[int | str | None, ...] | None, WorkoutSet] = {}
    if prior is not None and "label_keys" in prior:
        previous = {
            tuple(key): row
            for key, row in zip(prior["label_keys"], prior["sets"], strict=True)
            if key is not None
        }
    old_note_only = prior.get("note_only", ()) if prior else ()
    names, retained_note_only = [], set()
    for number, i in enumerate(active, 1):
        saved = previous.get(set_label_key(rows[i])) if previous and number not in relabelled else None
        if saved and saved[1]:
            names.append(cast("str", saved[1]))
            if saved[0] in old_note_only:
                retained_note_only.add(number)
        else:
            names.append(recorded_label(rows[i], "garmin_en", journal.catalog()))
    return names, retained_note_only


def save_recorded_edits(
    repository: ActivityEditor,
    journal: EditJournal,
    activity_id: int,
    workout: tuple[str, date, ActivityState],
    rows: list[ExerciseSet],
    prior: WorkoutLog | None,
    *,
    report: SaveReporter,
) -> bool:
    title, day, before = workout
    original = before["sets"]["exerciseSets"]
    if rows == original:
        return False
    active = [i for i, row in enumerate(original) if row["setType"] == ACTIVE_SET]
    relabelled = {
        number
        for number, i in enumerate(active, 1)
        if rows[i] is not original[i] and recorded_name(rows[i]) != recorded_name(original[i])
    }
    description = without_note_sets(before["description"], relabelled)
    after: ActivityState = {
        "sets": before["sets"] | {"exerciseSets": rows},
        "description": description,
    }
    if program_from_garmin := (
        prior is None or "program" not in prior or prior.get("program_from_garmin", False)
    ):
        program = title
    else:
        program = prior["program"]
    names, retained_note_only = _recorded_names(journal, prior, rows, active, relabelled)
    save_update(
        repository,
        journal,
        activity_id,
        before,
        after,
        day=day,
        program=program,
        names=names,
        prior=prior,
        program_from_garmin=program_from_garmin,
        retained_note_only=retained_note_only,
        report=report,
    )
    return True
