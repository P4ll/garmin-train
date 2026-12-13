from uuid import uuid4

from garmin_train.application.ports import ActivityEditor, EditJournal
from garmin_train.domain.activity import (
    kg,
    note_set_names,
    number_or_none,
    recorded_name,
    set_label_key,
    snapshot_values,
    without_note_sets,
)
from garmin_train.domain.constants.activity import ACTIVE_SET
from garmin_train.i18n import terminal_text, tr


def check_current(latest, before):
    if (
        latest["sets"]["exerciseSets"] != before["sets"]["exerciseSets"]
        or latest["description"] != before["description"]
    ):
        raise ValueError(tr("The workout changed during preview. Open it again."))


def write_changes(repository, activity_id, before, after):
    if before["sets"]["exerciseSets"] != after["sets"]["exerciseSets"]:
        repository.save_sets(activity_id, after["sets"])
    if before["description"] != after["description"]:
        repository.save_description(activity_id, after["description"])


def check_saved(saved, after):
    error = "Garmin did not confirm the changes. Check the activity and the backup."
    try:
        matches = (
            snapshot_values(saved) == snapshot_values(after) and saved["description"] == after["description"]
        )
    except (AttributeError, ArithmeticError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(tr(error)) from exc
    if not matches:
        raise ValueError(tr(error))


def validated_set_values(state):
    rows = state["sets"]["exerciseSets"]
    if not isinstance(rows, list):
        raise ValueError("Invalid workout snapshot")
    for row in rows:
        if not all(number_or_none(row.get(field)) for field in ("repetitionCount", "weight")):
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
                for ex in exercises
            )
        ):
            raise ValueError("Invalid recorded exercises")
    return snapshot_values(state)


def _recovery_status(actual, before, after):
    if actual == before:
        return tr("unchanged")
    if actual == after:
        return tr("confirmed")
    return tr("unknown")


def _report_recovery(journal, backup, actual, before, after, report):
    sets = note = tr("unknown")
    if isinstance(actual, dict):
        try:
            sets = _recovery_status(
                validated_set_values(actual), validated_set_values(before), validated_set_values(after)
            )
        except (AttributeError, ArithmeticError, KeyError, TypeError, ValueError):
            pass
        note = _recovery_status(actual.get("description"), before["description"], after["description"])
    report(tr("Garmin readback — sets: {sets}; note: {note}.", sets=sets, note=note), error=True)
    report(tr("Restore with: {command}", command=journal.restore_command(backup)), error=True)


def _workout_log(activity_id, actual, revision, day, program, names, program_from_garmin, retained_note_only):
    rows = (row for row in actual["sets"]["exerciseSets"] if row["setType"] == ACTIVE_SET)
    note_names = note_set_names(actual["description"])
    sets, label_keys, note_only = [], [], []
    for number, (name, row) in enumerate(zip(names, rows, strict=True), 1):
        if note_names and (note_name := note_names.get(str(number))) is not None:
            name = note_name
            note_only.append(number)
        elif number in retained_note_only:
            note_only.append(number)
        sets.append([number, name, row.get("repetitionCount"), kg(row.get("weight")), row.get("duration")])
        label_keys.append(set_label_key(row))
    log = {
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


def save_update(
    repository: ActivityEditor,
    journal: EditJournal,
    activity_id,
    before,
    after,
    *,
    day,
    program,
    names,
    prior,
    report,
    alias_updates=None,
    program_from_garmin=False,
    retained_note_only=(),
):
    errors = (ValueError, OSError, KeyError, KeyboardInterrupt, *journal.errors, *repository.errors)
    with journal.lock(activity_id):
        if journal.read(activity_id) != prior:
            raise ValueError(tr("The local workout log changed during preview. Open the workout again."))
        _, _, latest = repository.read_activity(activity_id)
        check_current(latest, before)
        revision = uuid4().hex
        backup = journal.backup(activity_id, before, after, prior, revision)
        report(tr("Backup: {path}", path=terminal_text(backup)))
        actual = None
        writing = True
        try:
            write_changes(repository, activity_id, before, after)
            writing = False
            _, _, actual = repository.read_activity(activity_id)
            check_saved(actual, after)
            log = _workout_log(
                activity_id, actual, revision, day, program, names, program_from_garmin, retained_note_only
            )
            journal.save(activity_id, log)
            if alias_updates:
                journal.save_aliases(alias_updates)
        except errors:
            if writing:
                try:
                    _, _, actual = repository.read_activity(activity_id)
                except errors:
                    pass
            _report_recovery(journal, backup, actual, before, after, report)
            raise
    url = f"https://connect.garmin.com/modern/activity/{activity_id}"
    report(tr("Garmin confirmed the update: {url}", url=url))


def recorded_label(row, key, catalog):
    code = recorded_name(row)
    entry = catalog.get(code)
    return entry[key] if entry else code


def save_recorded_edits(
    repository: ActivityEditor, journal: EditJournal, activity_id, workout, rows, prior, *, report
):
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
    after = {"sets": before["sets"] | {"exerciseSets": rows}, "description": description}
    program_from_garmin = prior is None or "program" not in prior or prior.get("program_from_garmin", False)
    program = title if program_from_garmin else prior["program"]
    previous = {}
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
            names.append(saved[1])
            if saved[0] in old_note_only:
                retained_note_only.add(number)
        else:
            names.append(recorded_label(rows[i], "garmin_en", journal.catalog()))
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
