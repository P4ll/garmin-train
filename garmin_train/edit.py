import sys

from garmin_train.activity import (
    assign_exercise,
    kg,
    parse_measurements,
    recorded_name,
    set_label_key,
    without_note_sets,
)
from garmin_train.catalog import catalog_rows, parse_code
from garmin_train.editor_input import latest_activity_id, set_selection
from garmin_train.i18n import language, terminal_text, tr
from garmin_train.repositories.files import exercise_catalog, read_aliases, read_workout
from garmin_train.review import save_update

PAGE_SIZE = 10


def _pick_exercise(target, query, aliases):
    matches = catalog_rows(query, None, "relevance", aliases)
    start = 0
    while True:
        end = min(start + PAGE_SIZE, len(matches))
        print(tr("Catalog for sets {target}: {first}–{last} of {total}",
                 target=target, first=start + 1 if end else 0, last=end, total=len(matches)))
        for index in range(start, end):
            code, name, _, _, _, _, matched_aliases = matches[index]
            suffix = f" — {terminal_text(matched_aliases)}" if matched_aliases else ""
            print(f"  {index + 1:>4}  {terminal_text(name)} ({terminal_text(code)}){suffix}")
        if not matches:
            print(tr("No exercises found."))
        print(tr("/SEARCH — filter, / — show all, n/p — next/previous, NUMBER — select, b — back."))
        command = input("catalog> ").strip()
        if command == "b":
            return None
        if command.startswith("/"):
            matches = catalog_rows(command[1:], None, "relevance", aliases)
            start = 0
        elif command == "n":
            if end < len(matches):
                start = end
        elif command == "p":
            start = max(0, start - PAGE_SIZE)
        elif (command.isdecimal() and len(command) <= len(str(end))
              and start < (number := int(command)) <= end):
            return parse_code(matches[number - 1][0], tr("Exercise {number}", number=number))
        else:
            print(tr("Choose an exercise number on this page."), file=sys.stderr)


def _label(row, key):
    code = recorded_name(row)
    entry = exercise_catalog().get(code)
    return entry[key] if entry else code


def _measurement(value):
    return "—" if value is None else terminal_text(value)


def _choose_activity(repository):
    activities = repository.strength_activities(20)
    if not activities:
        print(tr("No strength workouts found."))
        return None
    print(tr("Recent strength workouts:"))
    ids = {}
    for number, activity in enumerate(activities, 1):
        activity_id = int(activity["activityId"])
        ids[str(number)] = activity_id
        day = terminal_text(activity["startTimeLocal"][:10])
        title = terminal_text(activity["activityName"])
        print(f"  {number}. {day} · {title} ({activity_id})")
    while True:
        answer = input(tr("Enter a workout number or q to quit: ")).strip()
        if answer == "q":
            return None
        if answer in ids:
            return ids[answer]
        print(tr("Choose a workout number from the list."), file=sys.stderr)


def save_recorded_edits(repository, root, activity_id, workout, rows, prior, *, report=None):
    title, day, before = workout
    original = before["sets"]["exerciseSets"]
    if rows == original:
        return False
    active = [i for i, row in enumerate(original) if row["setType"] == "ACTIVE"]
    relabelled = {number for number, i in enumerate(active, 1)
                  if rows[i] is not original[i] and recorded_name(rows[i]) != recorded_name(original[i])}
    description = without_note_sets(before["description"], relabelled)
    after = {"sets": before["sets"] | {"exerciseSets": rows}, "description": description}
    program_from_garmin = prior is None or "program" not in prior or prior.get("program_from_garmin", False)
    program = title if program_from_garmin else prior["program"]
    previous = {}
    if prior is not None and "label_keys" in prior:
        previous = {tuple(key): row for key, row in zip(prior["label_keys"], prior["sets"], strict=True)
                    if key is not None}
    old_note_only = prior.get("note_only", ()) if prior else ()
    names, retained_note_only = [], set()
    for number, i in enumerate(active, 1):
        saved = previous.get(set_label_key(rows[i])) if previous and number not in relabelled else None
        if saved and saved[1]:
            names.append(saved[1])
            if saved[0] in old_note_only:
                retained_note_only.add(number)
        else:
            names.append(_label(rows[i], "garmin_en"))
    save_update(repository, root, activity_id, before, after, day=day, program=program, names=names,
                prior=prior, program_from_garmin=program_from_garmin, retained_note_only=retained_note_only, report=report)
    return True


def edit_workout(repository, root, activity_id):
    if activity_id is None:
        activity_id = latest_activity_id(repository)
    elif activity_id == "choose":
        activity_id = _choose_activity(repository)
    if activity_id is None:
        return
    workout = repository.read_activity(activity_id)
    title, day, before = workout
    prior = read_workout(root, activity_id)
    aliases = read_aliases(root)
    original = before["sets"]["exerciseSets"]
    active = [i for i, row in enumerate(original) if row["setType"] == "ACTIVE"]
    rows = original.copy()
    name_key = "name_ru" if language.get() == "ru" else "garmin_en"

    def show():
        print(tr("Selected workout: {day} · {title} ({activity_id})",
                 day=day, title=terminal_text(title), activity_id=activity_id))
        print(f"{tr('Set'):>6}   {tr('Reps'):>5}  {tr('kg'):>7}  {tr('Exercise')}")
        for number, i in enumerate(active, 1):
            row = rows[i]
            changed = "*" if row != original[i] else " "
            reps, weight = _measurement(row.get("repetitionCount")), _measurement(kg(row.get("weight")))
            label = _label(row, name_key) or tr("Unknown")
            print(f"{number:>6} {changed} {reps:>5}  {weight:>7}  {terminal_text(label)}")
        print(tr("SETS [SEARCH] — pick an exercise (e.g. 1-3 or 1, 3), measure SETS REPS [KG] — "
                 "edit measurements (. keep, - clear)."))
        print(tr("show — preview, save — write to Garmin, q — quit."))

    show()
    while True:
        command = input("> ").strip()
        if command == "q":
            return
        if command == "save":
            if not save_recorded_edits(repository, root, activity_id, workout, rows, prior):
                print(tr("No changes to save."))
            return
        if command in ("", "show"):
            show()
            continue
        fields = command.split()
        measure = fields[0] == "measure"
        try:
            if measure:
                fields = fields[1:]
                if len(fields) < 2:
                    raise ValueError(tr("Enter measure SETS REPS [KG]."))
            target, selected, values = set_selection(fields, len(active))
            if measure:
                if not 1 <= len(values) <= 2:
                    raise ValueError(tr("Enter measure SETS REPS [KG]."))
                changes = parse_measurements(values)
                for number in selected:
                    i = active[number]
                    rows[i] = rows[i] | changes
            elif (code := _pick_exercise(target, " ".join(values), aliases)) is not None:
                for number in selected:
                    i = active[number]
                    rows[i] = assign_exercise(rows[i], code)
            show()
        except (ValueError, ArithmeticError) as exc:
            print(tr("Error: {message}", message=terminal_text(exc)), file=sys.stderr)
