import sys
from dataclasses import replace
from datetime import date
from math import isfinite
from uuid import uuid4

from garmin_train.activity import (
    apply_program,
    exercise_code,
    kg,
    parse_integer,
    parse_measurements,
    propose,
    recorded_name,
    set_label_key,
    snapshot_values,
)
from garmin_train.catalog import format_code, normalize, parse_code
from garmin_train.i18n import terminal_text, tr
from garmin_train.programs import parse_text_program
from garmin_train.repositories import files


def _write_and_check(repository, activity_id, before, after):
    _, _, latest = repository.read_activity(activity_id)
    if (latest["sets"]["exerciseSets"] != before["sets"]["exerciseSets"]
            or latest["description"] != before["description"]):
        raise ValueError(tr("The workout changed during preview. Open it again."))
    if before["sets"]["exerciseSets"] != after["sets"]["exerciseSets"]:
        repository.save_sets(activity_id, after["sets"])
    if before["description"] != after["description"]:
        repository.save_description(activity_id, after["description"])
    _, _, saved = repository.read_activity(activity_id)
    if snapshot_values(saved) != snapshot_values(after) or saved["description"] != after["description"]:
        raise ValueError(tr("Garmin did not confirm the changes. Check the activity and the backup."))
    return saved


def save_update(repository, root, activity_id, before, after, *, day, program, names, prior):
    with files.lock_workout(root, activity_id):
        if files.read_workout(root, activity_id) != prior:
            raise ValueError(tr("The local workout log changed during preview. Open the workout again."))
        revision = uuid4().hex
        backup = files.backup_workout(root, activity_id, before, after, prior, revision)
        print(tr("Backup: {path}", path=terminal_text(backup)), flush=True)
        saved = _write_and_check(repository, activity_id, before, after)
        rows = (row for row in saved["sets"]["exerciseSets"] if row["setType"] == "ACTIVE")
        sets, label_keys = [], []
        for number, (name, row) in enumerate(zip(names, rows, strict=True), 1):
            sets.append([number, name, row.get("repetitionCount"), kg(row.get("weight")), row.get("duration")])
            label_keys.append(set_label_key(row))
        files.save_workout(root, activity_id, {"date": day.isoformat(), "program": program, "activity_id": activity_id,
                                               "sets": sets, "label_keys": label_keys, "revision": revision})
    url = f"https://connect.garmin.com/modern/activity/{activity_id}"
    print(tr("Garmin confirmed the update: {url}", url=url))


def _plan_changes(exercises, assignments):
    configured = {number: [] for number, ex in enumerate(exercises, 1) if ex.measurements is not None}
    changes = {}
    if configured:
        for index, choice in assignments.items():
            if choice in configured:
                configured[choice].append(index)
        for choice, indices in configured.items():
            plan = exercises[choice - 1].measurements
            if len(indices) == len(plan):
                changes.update(zip(indices, plan, strict=True))
            else:
                print(tr("Exercise {number}: skipping planned reps and weight ({assigned} sets assigned, {expected} expected).",
                         number=choice, assigned=len(indices), expected=len(plan)))
    return changes


def _shown_measurement(before, after):
    old = "—" if before is None else before
    new = "—" if after is None else after
    return new if old == new else f"{old} → {new}"


def review(repository, root, activity_id, program, preview):
    if activity_id is None:
        items = repository.strength_activities(1)
        if not items:
            print(tr("No strength workouts found."))
            return
        activity_id = int(items[0]["activityId"])
    title, day, before = repository.read_activity(activity_id)
    prior = None if preview else files.read_workout(root, activity_id)
    if program is None:
        print(tr("Selected workout: {day} · {title} ({activity_id})",
                 day=day, title=terminal_text(title), activity_id=activity_id))
        print(tr("Paste a program: one exercise per line, optionally with set numbers. End with a line containing only a dot."))
        lines = []
        while (line := input().strip()) != ".":
            lines.append(line)
        program = "\n".join(lines)

    numbered = None
    alias_updates = {}
    if isinstance(program, str):
        program, exercises, numbered = parse_text_program(program, title, files.read_aliases(root))
    else:
        program, exercises = program
    assignments = propose(before, exercises, numbered)
    indices = list(assignments)
    original = before["sets"]["exerciseSets"]
    rows = original
    manual = {}

    def show():
        nonlocal rows
        rows = original
        print(f"{day} · {terminal_text(title)} ({activity_id}) → {terminal_text(program)}")
        for number, ex in enumerate(exercises, 1):
            target = terminal_text(format_code(ex.code)) if ex.code else tr("note only; Garmin code unchanged")
            count = f" × {ex.count}" if ex.count is not None and numbered is None else ""
            print(f"  {number}: {terminal_text(ex.name)}{count} ({target})")
        planned = _plan_changes(exercises, assignments)
        for number, (i, choice) in enumerate(assignments.items(), 1):
            changes = planned.get(i)
            if i in manual:
                changes = changes | manual[i] if changes else manual[i]
            row = original[i]
            if changes:
                if rows is original:
                    rows = original.copy()
                rows[i] = row | changes
            name = "?" if choice is None else exercises[choice - 1].name if choice else tr("keep Garmin label")
            print(tr("  Set {number}: {recorded} → {name}; reps {reps}, kg {weight}",
                     number=number, recorded=terminal_text(recorded_name(row) or tr("Unknown")), name=terminal_text(name),
                     reps=terminal_text(_shown_measurement(row.get("repetitionCount"), rows[i].get("repetitionCount"))),
                     weight=_shown_measurement(kg(row.get("weight")), kg(rows[i].get("weight")))))
        if None in assignments.values():
            print(tr("Sets cannot be matched unambiguously. Choose an exercise for each set marked ?"))

    show()
    if preview:
        return
    print(tr("Edit: SET EXERCISE [REPS [KG]]; 0 keeps the Garmin label, "
             ". keeps a value, and - clears it."))
    print(tr("code EXERCISE GARMIN_CODE links a name to a catalog entry."))
    print(tr("show — preview, save — write to Garmin, q — quit."))
    while True:
        command = input("> ").split()
        if not command or command == ["show"]:
            show()
            continue
        if command == ["q"]:
            return
        try:
            if command == ["save"]:
                after, names = apply_program(before, rows, assignments, exercises)
                break
            if command[0] == "code":
                error = "Enter code, the exercise number, and its Garmin code."
                if len(command) != 3 or not 1 <= (choice := parse_integer(command[1], error)) <= len(exercises):
                    raise ValueError(tr(error))
                code = parse_code(command[2], tr("Exercise {number}", number=choice))
                alias_updates[normalize(exercises[choice - 1].name)] = format_code(code)
                exercises[choice - 1] = replace(exercises[choice - 1], code=code)
                show()
                continue
            error = "Enter a set number and an exercise number; see show."
            if not 2 <= len(command) <= 4:
                raise ValueError(tr(error))
            number, choice = (parse_integer(value, error) for value in command[:2])
            if not 1 <= number <= len(indices) or not 0 <= choice <= len(exercises):
                raise ValueError(tr("No such set or exercise; see show."))
            i = indices[number - 1]
            if changes := parse_measurements(command[2:]):
                if i in manual:
                    manual[i].update(changes)
                else:
                    manual[i] = changes
            assignments[i] = choice
            show()
        except (ValueError, ArithmeticError) as exc:
            print(tr("Error: {message}", message=terminal_text(exc)), file=sys.stderr)

    save_update(repository, root, activity_id, before, after, day=day, program=program, names=names, prior=prior)
    if alias_updates:
        files.save_aliases(root, alias_updates)


def _number_or_none(value):
    return value is None or type(value) is int or (type(value) is float and isfinite(value))


def _validate_prior(prior, activity_id):
    if prior is None:
        return
    if (type(prior["activity_id"]) is not int or prior["activity_id"] != activity_id
            or not isinstance(prior["program"], str) or not isinstance(prior["sets"], list)):
        raise ValueError("Invalid workout log")
    date.fromisoformat(prior["date"])
    for number, name, reps, weight, duration in prior["sets"]:
        if (type(number) is not int or not isinstance(name, str)
                or not all(map(_number_or_none, (reps, weight, duration)))):
            raise ValueError("Invalid workout log row")
    if "label_keys" in prior:
        keys = prior["label_keys"]
        if (not isinstance(keys, list) or len(keys) != len(prior["sets"])
                or any(key is not None and (not isinstance(key, list) or len(key) != 4
                       or any(type(part) not in (int, str, type(None)) for part in key)) for key in keys)):
            raise ValueError("Invalid workout log labels")


def _backup_values(state):
    rows = state["sets"]["exerciseSets"]
    if not isinstance(state["description"], str) or not isinstance(rows, list):
        raise ValueError("Invalid workout snapshot")
    for row in rows:
        if not all(_number_or_none(row.get(field)) for field in ("repetitionCount", "weight")):
            raise ValueError("Invalid recorded measurements")
        exercises = row.get("exercises")
        if exercises is not None and (not isinstance(exercises, list) or any(
            any(ex.get(field) is not None and not isinstance(ex[field], str) for field in ("category", "name"))
            or not _number_or_none(ex.get("probability"))
            for ex in exercises
        )):
            raise ValueError("Invalid recorded exercises")
    return snapshot_values(state)


def _read_backup(backup_path):
    backup = files.read_json(backup_path)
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
        if ([row[:5] for row in before_values] != [row[:5] for row in after_values]
                or not any(row[0] == "ACTIVE" for row in before_values)):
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
    for row, original, changed in zip(
        sets["exerciseSets"], before["sets"]["exerciseSets"], after["sets"]["exerciseSets"], strict=True,
    ):
        restored = row
        for field, comparable in (
            ("repetitionCount", lambda item: item.get("repetitionCount")),
            ("weight", lambda item: kg(item.get("weight"))),
            ("exercises", _exercise_values),
        ):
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


def restore(repository, root, backup_path):
    activity_id, before, after, prior, revision, before_values, after_values = _read_backup(backup_path)
    title, day, current = repository.read_activity(activity_id)
    conflict = "The workout changed after this update. Restoring could overwrite those changes."
    if (snapshot_values(current) not in (before_values, after_values)
            or current["description"] not in (before["description"], after["description"])):
        raise ValueError(tr(conflict))
    restored = _restore_state(current, before, after, conflict)
    journal = files.read_workout(root, activity_id)
    log_error = "The local workout log does not match this backup. Restoring could overwrite newer changes."
    if journal != prior and (revision is None or journal is None or journal.get("revision") != revision):
        raise ValueError(tr(log_error))
    prompt = tr("{day} · {title} ({activity_id}). Type restore to continue: ",
                day=day, title=terminal_text(title), activity_id=activity_id)
    if input(prompt).strip() != "restore":
        return
    with files.lock_workout(root, activity_id):
        if files.read_workout(root, activity_id) != journal:
            raise ValueError(tr(log_error))
        _write_and_check(repository, activity_id, current, restored)
        files.save_workout(root, activity_id, prior)
    print(tr("Garmin confirmed the original sets and note."))
