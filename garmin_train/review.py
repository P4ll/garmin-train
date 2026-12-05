import sys
from dataclasses import replace

from garmin_train.activity import (
    apply_program,
    change_measurements,
    kg,
    parse_integer,
    propose,
    recorded_name,
    snapshot_values,
)
from garmin_train.catalog import format_code, normalize, parse_code
from garmin_train.i18n import tr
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


def review(repository, root, activity_id, program, preview, *, fallback_title=None):
    title, day, before = repository.read_activity(activity_id)
    aliases = previous = numbered = None
    if isinstance(program, str):
        previous = files.read_aliases(root)
        aliases = previous.copy()
        program, exercises, numbered = parse_text_program(program, fallback_title or title, aliases)
    else:
        program, exercises = program
    assignments = propose(before, exercises, numbered)
    indices = list(assignments)
    original = before["sets"]["exerciseSets"]
    labels_only = aliases is not None
    rows = original if labels_only else original.copy()

    def show():
        print(f"{day} · {title} ({activity_id}) → {program}")
        for number, ex in enumerate(exercises, 1):
            target = format_code(ex.code) if ex.code else tr("note only; Garmin code unchanged")
            count = f" × {ex.count}" if ex.count is not None and numbered is None else ""
            print(f"  {number}: {ex.name}{count} ({target})")
        for number, (i, choice) in enumerate(assignments.items(), 1):
            row = rows[i]
            name = "?" if choice is None else exercises[choice - 1].name if choice else tr("keep Garmin label")
            reps, weight = row.get("repetitionCount"), kg(row.get("weight"))
            print(tr("  Set {number}: {recorded} → {name}; reps {reps}, kg {weight}",
                     number=number, recorded=recorded_name(original[i]), name=name,
                     reps=reps if reps is not None else "—", weight=weight if weight is not None else "—"))
        if None in assignments.values():
            print(tr("Sets cannot be matched unambiguously. Choose an exercise for each set marked ?"))

    show()
    if preview:
        return
    if labels_only:
        print(tr("Edit: SET EXERCISE; 0 keeps the Garmin label. Weight and reps are unchanged.\n"
                 "code EXERCISE GARMIN_CODE links a name to a catalog entry."))
    else:
        print(tr("Edit: SET EXERCISE [REPS [KG]]; 0 keeps the Garmin label, "
                 ". keeps a value, and - clears it."))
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
            if labels_only and command[0] == "code":
                error = "Enter code, the exercise number, and its Garmin code."
                if len(command) != 3 or not 1 <= (choice := parse_integer(command[1], error)) <= len(exercises):
                    raise ValueError(tr(error))
                code = parse_code(command[2], tr("Exercise {number}", number=choice))
                key = normalize(exercises[choice - 1].name)
                aliases[key] = format_code(code)
                for i, ex in enumerate(exercises):
                    if normalize(ex.name) == key:
                        exercises[i] = replace(ex, code=code)
                show()
                continue
            if labels_only and len(command) > 2:
                raise ValueError(tr("This mode changes only the exercise: SET EXERCISE."))
            error = "Enter a set number and an exercise number; see show."
            if not 2 <= len(command) <= 4:
                raise ValueError(tr(error))
            number, choice = (parse_integer(value, error) for value in command[:2])
            if not 1 <= number <= len(indices) or not 0 <= choice <= len(exercises):
                raise ValueError(tr("No such set or exercise; see show."))
            i = indices[number - 1]
            if not labels_only:
                rows[i] = change_measurements(rows[i], command[2:])
            assignments[i] = choice
            show()
        except (ValueError, ArithmeticError) as exc:
            print(tr("Error: {message}", message=exc), file=sys.stderr)

    backup = files.backup_workout(root, activity_id, before, after)
    print(tr("Backup: {path}", path=backup))
    saved = _write_and_check(repository, activity_id, before, after)
    log = {"date": day.isoformat(), "program": program, "activity_id": activity_id, "sets": []}
    for number, (i, name) in enumerate(zip(indices, names, strict=True), 1):
        row = saved["sets"]["exerciseSets"][i]
        log["sets"].append([number, name, row.get("repetitionCount"), kg(row.get("weight")), row.get("duration")])
    files.save_workout(root, activity_id, log)
    url = f"https://connect.garmin.com/modern/activity/{activity_id}"
    print(tr("Garmin confirmed the update: {url}", url=url))
    if aliases is not None and aliases != previous:
        files.save_aliases(root, aliases)


def latest(repository, root, preview, *, text=None):
    items = repository.strength_activities(1)
    if not items:
        print(tr("No strength workouts found."))
        return
    activity = items[0]
    activity_id = int(activity["activityId"])
    title = activity.get("activityName") or tr("Strength workout")
    print(tr("Latest strength workout: {start} · {title} ({activity_id})",
             start=activity["startTimeLocal"], title=title, activity_id=activity_id))
    if text is None:
        print(tr("Paste a program: one exercise per line, optionally with set numbers. End with a line containing only a dot."))
        lines = []
        while (line := input().strip()) != ".":
            lines.append(line)
        text = "\n".join(lines)
    review(repository, root, activity_id, text, preview, fallback_title=title)


def restore(repository, root, backup_path):
    backup = files.read_json(backup_path)
    activity_id = backup["activity_id"]
    if type(activity_id) is not int or activity_id < 1:
        raise ValueError(tr("Invalid activity ID in the backup."))
    before, after = backup["before"], backup["after"]
    title, day, current = repository.read_activity(activity_id)
    if (snapshot_values(current) not in (snapshot_values(before), snapshot_values(after))
            or current["description"] not in (before["description"], after["description"])):
        raise ValueError(tr("The workout changed after this update. Restoring could overwrite those changes."))
    prompt = tr("{day} · {title} ({activity_id}). Type restore to continue: ",
                day=day, title=title, activity_id=activity_id)
    if input(prompt).strip() != "restore":
        return
    _write_and_check(repository, activity_id, current, before)
    files.save_workout(root, activity_id, backup["prior"])
    print(tr("Garmin confirmed the original sets and note."))
