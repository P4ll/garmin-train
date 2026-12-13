import sys
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import cast

from garmin_train.application.edits import save_update
from garmin_train.application.restore import restore as restore_backup
from garmin_train.cli.editor_input import latest_activity_id, report_save, set_selection
from garmin_train.domain.activity import (
    ExerciseSet,
    Measurements,
    apply_program,
    kg,
    parse_integer,
    parse_measurements,
    planned_measurements,
    propose,
    recorded_name,
)
from garmin_train.domain.catalog import format_code, normalize, parse_code
from garmin_train.domain.programs import Exercise, parse_text_program
from garmin_train.i18n import terminal_text, tr
from garmin_train.repositories.files import read_aliases
from garmin_train.repositories.garmin import GarminRepository
from garmin_train.repositories.journal import Journal


def _shown_measurement(before: float | None, after: float | None) -> str | int | float:
    old = "—" if before is None else before
    new = "—" if after is None else after
    return new if old == new else f"{old} → {new}"


def review(
    repository: GarminRepository,
    root: Path,
    activity_id: int | None,
    program: str | tuple[str, list[Exercise]] | None,
    preview: bool,
) -> None:
    if activity_id is None:
        activity_id = latest_activity_id(repository)
        if activity_id is None:
            return
    title, day, before = repository.read_activity(activity_id)
    journal = Journal(root)
    prior = None if preview else journal.read(activity_id)
    if program is None:
        print(
            tr(
                "Selected workout: {day} · {title} ({activity_id})",
                day=day,
                title=terminal_text(title),
                activity_id=activity_id,
            )
        )
        print(
            tr(
                "Paste a program: one exercise per line, optionally with set numbers. End with a line containing only a dot."
            )
        )
        lines = []
        while (line := input().strip()) != ".":
            lines.append(line)
        program = "\n".join(lines)

    numbered = None
    alias_updates = {}
    if isinstance(program, str):
        program, exercises, numbered = parse_text_program(program, title, read_aliases(root), journal.catalog())
    else:
        program, exercises = program
    assignments = propose(before, exercises, numbered)
    original = before["sets"]["exerciseSets"]
    rows = original
    manual: dict[int, Measurements] = {}

    def show() -> None:
        nonlocal rows
        rows = original
        print(f"{day} · {terminal_text(title)} ({activity_id}) → {terminal_text(program)}")
        for number, ex in enumerate(exercises, 1):
            target = terminal_text(format_code(ex.code)) if ex.code else tr("note only; Garmin code unchanged")
            count = f" × {ex.count}" if ex.count is not None and numbered is None else ""
            print(f"  {number}: {terminal_text(ex.name)}{count} ({target})")
        planned, skipped = planned_measurements(exercises, assignments)
        for number, assigned, expected in skipped:
            print(
                tr(
                    "Exercise {number}: skipping planned reps and weight ({assigned} sets assigned, {expected} expected).",
                    number=number,
                    assigned=assigned,
                    expected=expected,
                )
            )
        for number, (i, choice) in enumerate(assignments.items(), 1):
            changes = planned.get(i)
            if i in manual:
                changes = changes | manual[i] if changes else manual[i]
            row = original[i]
            if changes:
                if rows is original:
                    rows = original.copy()
                rows[i] = cast(ExerciseSet, row | changes)
            if choice is None:
                name = "?"
            else:
                name = exercises[choice - 1].name if choice else tr("keep Garmin label")
            print(
                tr(
                    "  Set {number}: {recorded} → {name}; reps {reps}, kg {weight}",
                    number=number,
                    recorded=terminal_text(recorded_name(row) or tr("Unknown")),
                    name=terminal_text(name),
                    reps=terminal_text(
                        _shown_measurement(row.get("repetitionCount"), rows[i].get("repetitionCount"))
                    ),
                    weight=_shown_measurement(kg(row.get("weight")), kg(rows[i].get("weight"))),
                )
            )
        if None in assignments.values():
            print(tr("Sets cannot be matched unambiguously. Choose an exercise for each set marked ?"))

    show()
    if preview:
        return
    indices = list(assignments)
    print(tr("Edit: SET EXERCISE [REPS [KG]]; 0 keeps the Garmin label, . keeps a value, and - clears it."))
    print(tr("Use a range or list (e.g. 2-5 1 or 2, 4-6 1) to assign an exercise to several sets."))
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
                code = parse_code(command[2], tr("Exercise {number}", number=choice), journal.catalog())
                exercise = exercises[choice - 1]
                alias_updates[normalize(exercise.name)] = format_code(code)
                exercises[choice - 1] = replace(exercise, code=code)
                show()
                continue
            error = "Enter a set number and an exercise number; see show."
            if len(command) < 2:
                raise ValueError(tr(error))
            target, selected, values = set_selection(command, len(indices))
            if not 1 <= len(values) <= 3:
                raise ValueError(tr(error))
            if len(values) > 1 and ("," in target or "-" in target):
                raise ValueError(tr("Set groups only accept an exercise number."))
            choice = parse_integer(values[0], error)
            if not 0 <= choice <= len(exercises):
                raise ValueError(tr("No such set or exercise; see show."))
            if changes := parse_measurements(values[1:]):
                manual.setdefault(indices[next(iter(selected))], {}).update(changes)
            for number in selected:
                assignments[indices[number]] = choice
            show()
        except (ValueError, ArithmeticError) as exc:
            print(tr("Error: {message}", message=terminal_text(exc)), file=sys.stderr)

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
        alias_updates=alias_updates,
        report=report_save,
    )


def restore(repository: GarminRepository, root: Path, backup_path: Path) -> None:
    def confirm(title: str, day: date, activity_id: int) -> bool:
        prompt = tr(
            "{day} · {title} ({activity_id}). Type restore to continue: ",
            day=day,
            title=terminal_text(title),
            activity_id=activity_id,
        )
        return input(prompt).strip() == "restore"

    if restore_backup(repository, Journal(root), backup_path, confirm=confirm):
        print(tr("Garmin confirmed the original sets and note."))
