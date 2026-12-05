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
from garmin_train.i18n import language, terminal_text, tr
from garmin_train.repositories.files import exercise_catalog, read_aliases, read_workout
from garmin_train.review import save_update

PAGE_SIZE = 10


def _set_selection(fields, count):
    end = 1
    while end < len(fields) and (fields[end - 1].endswith(",") or fields[end].startswith(",")):
        end += 1
    target = " ".join(fields[:end])
    selected = set()
    for token in target.split(","):
        first, sep, last = token.partition("-")
        try:
            first = int(first)
            last = int(last) if sep else first
        except ValueError:
            break
        if not 1 <= first <= last <= count:
            break
        selected.update(range(first - 1, last))
    else:
        return target, selected, fields[end:]
    raise ValueError(tr("Invalid set number or range: {token}.", token=target))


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
        elif command.isdecimal() and len(command) <= len(str(end)) and start < (number := int(command)) <= end:
            return parse_code(matches[number - 1][0], tr("Exercise {number}", number=number))
        else:
            print(tr("Choose an exercise number on this page."), file=sys.stderr)


def _label(row, key):
    code = recorded_name(row)
    entry = exercise_catalog().get(code)
    return entry[key] if entry else code


def _measurement(value):
    return "—" if value is None else terminal_text(value)


def edit_workout(repository, root, activity_id):
    title, day, before = repository.read_activity(activity_id)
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
            if rows == original:
                print(tr("No changes to save."))
                return
            relabelled = {number for number, i in enumerate(active, 1)
                          if rows[i] is not original[i] and recorded_name(rows[i]) != recorded_name(original[i])}
            description = without_note_sets(before["description"], relabelled)
            after = {"sets": before["sets"] | {"exerciseSets": rows}, "description": description}
            program = prior["program"] if prior is not None else title
            previous = {}
            if prior is not None and "label_keys" in prior:
                previous = {
                    tuple(key): row[1] for key, row in zip(prior["label_keys"], prior["sets"], strict=True)
                    if key is not None
                }
            names = (
                (previous and previous.get(set_label_key(rows[i]))) or _label(rows[i], "garmin_en") for i in active
            )
            save_update(repository, root, activity_id, before, after, day=day, program=program, names=names, prior=prior)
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
            target, selected, values = _set_selection(fields, len(active))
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
