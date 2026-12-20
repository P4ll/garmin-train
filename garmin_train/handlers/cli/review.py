import sys
from datetime import date
from pathlib import Path

from garmin_train.handlers.cli.editor_input import (
    latest_activity_id,
    report_save,
    set_selection,
)
from garmin_train.i18n import terminal_text, tr
from garmin_train.models.activity import ActivityState
from garmin_train.models.program import Program
from garmin_train.services.ports import Garmin, Journal
from garmin_train.services.programs.drafts import ProgramDraft
from garmin_train.services.workouts.edits import save_update
from garmin_train.services.workouts.restore import restore as restore_backup


def _shown_measurement(before: float | None, after: float | None) -> str | int | float:
    old = "—" if before is None else before
    new = "—" if after is None else after
    return new if old == new else f"{old} → {new}"


def _read_program(title: str, day: date, activity_id: int) -> str:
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
    return "\n".join(lines)


def _show_review(draft: ProgramDraft, heading: str) -> None:
    print(heading)
    for number, (name, sets, code) in enumerate(draft.labels(), 1):
        target = terminal_text(code) if code else tr("note only; Garmin code unchanged")
        count = f" × {sets}" if sets is not None else ""
        print(f"  {number}: {terminal_text(name)}{count} ({target})")
    for number, assigned, expected in draft.project():
        print(
            tr(
                "Exercise {number}: skipping planned reps and weight ({assigned} sets assigned, {expected} expected).",
                number=number,
                assigned=assigned,
                expected=expected,
            )
        )
    for number, (recorded, name, reps, new_reps, weight, new_weight) in enumerate(draft.preview(), 1):
        print(
            tr(
                "  Set {number}: {recorded} → {name}; reps {reps}, kg {weight}",
                number=number,
                recorded=terminal_text(recorded or tr("Unknown")),
                name=terminal_text(name),
                reps=terminal_text(_shown_measurement(reps, new_reps)),
                weight=_shown_measurement(weight, new_weight),
            )
        )
    if None in draft.assignments.values():
        print(tr("Sets cannot be matched unambiguously. Choose an exercise for each set marked ?"))


def _apply_review_command(draft: ProgramDraft, command: list[str]) -> None:
    if command[0] == "code":
        error = "Enter code, the exercise number, and its Garmin code."
        if len(command) != 3:
            raise ValueError(tr(error))
        draft.set_code(command[1], command[2], error)
        return

    error = "Enter a set number and an exercise number; see show."
    if len(command) < 2:
        raise ValueError(tr(error))
    target, selected, values = set_selection(command, len(draft.indices))
    if not 1 <= len(values) <= 3:
        raise ValueError(tr(error))
    if len(values) > 1 and ("," in target or "-" in target):
        raise ValueError(tr("Set groups only accept an exercise number."))
    draft.assign(selected, values, error)


def _review_changes(draft: ProgramDraft, heading: str) -> tuple[ActivityState, list[str]] | None:
    print(tr("Edit: SET EXERCISE [REPS [KG]]; 0 keeps the Garmin label, . keeps a value, and - clears it."))
    print(tr("Use a range or list (e.g. 2-5 1 or 2, 4-6 1) to assign an exercise to several sets."))
    print(tr("code EXERCISE GARMIN_CODE links a name to a catalog entry."))
    print(tr("show — preview, save — write to Garmin, q — quit."))
    while True:
        command = input("> ").split()
        if not command or command == ["show"]:
            _show_review(draft, heading)
            continue
        if command == ["q"]:
            return None
        try:
            if command == ["save"]:
                return draft.apply()
            _apply_review_command(draft, command)
            _show_review(draft, heading)
        except (ValueError, ArithmeticError) as exc:
            print(tr("Error: {message}", message=terminal_text(exc)), file=sys.stderr)


def review(
    repository: Garmin,
    journal: Journal,
    activity_id: int | None,
    program: str | Program | None,
    preview: bool,
) -> None:
    if activity_id is None:
        activity_id = latest_activity_id(repository)
        if activity_id is None:
            return
    title, day, before = repository.read_activity(activity_id)
    prior = None if preview else journal.read(activity_id)
    if program is None:
        program = _read_program(title, day, activity_id)

    draft = ProgramDraft(before, journal, program, title)
    heading = f"{day} · {terminal_text(title)} ({activity_id}) → {terminal_text(draft.name)}"
    _show_review(draft, heading)
    if preview:
        return
    changes = _review_changes(draft, heading)
    if changes is None:
        return

    after, names = changes
    save_update(
        repository,
        journal,
        activity_id,
        before,
        after,
        day=day,
        program=draft.name,
        names=names,
        prior=prior,
        alias_updates=draft.alias_updates,
        report=report_save,
    )


def restore(repository: Garmin, journal: Journal, backup_path: Path) -> None:
    def confirm(title: str, day: date, activity_id: int) -> bool:
        prompt = tr(
            "{day} · {title} ({activity_id}). Type restore to continue: ",
            day=day,
            title=terminal_text(title),
            activity_id=activity_id,
        )
        return input(prompt).strip() == "restore"

    if restore_backup(repository, journal, backup_path, confirm=confirm):
        print(tr("Garmin confirmed the original sets and note."))
