from collections.abc import Iterator, Sequence
from itertools import groupby
from pathlib import Path
from typing import TypedDict, cast

from garmin_train.application import plan
from garmin_train.application.workspace import Workspace
from garmin_train.domain.catalog import format_code
from garmin_train.domain.plan import Slot
from garmin_train.domain.programs import Exercise, program_name


class DraftRow(TypedDict):
    name: str
    code: str
    rest: str
    sets: list[list[str]]


def _measurements(row: dict[str, int | None]) -> list[str]:
    reps = weight = ""
    if "repetitionCount" in row:
        reps = "-" if row["repetitionCount"] is None else str(row["repetitionCount"])
    if "weight" in row:
        raw_weight = cast(int, row["weight"])
        weight = "-" if raw_weight == -1 else str(raw_weight / 1000)
    return [reps, weight]


def draft(exercises: Sequence[Exercise]) -> list[DraftRow]:
    return [
        {
            "name": exercise.name,
            "code": format_code(exercise.code) if exercise.code else "-",
            "rest": "" if exercise.rest_seconds is None else str(exercise.rest_seconds),
            "sets": [_measurements(row) for row in exercise.measurements]
            if exercise.measurements
            else [["", ""] for _ in range(cast(int, exercise.count))],
        }
        for exercise in exercises
    ]


def journal_draft(workspace: Workspace, ident: int) -> tuple[str, list[DraftRow]] | None:
    if (log := workspace.journal.read(ident)) is None:
        return None
    catalog = workspace.journal.catalog()
    note_only, keys = set(log.get("note_only") or ()), log.get("label_keys") or ()

    def rows() -> Iterator[tuple[tuple[str, str], list[str]]]:
        for index, (number, raw_label, reps, weight, _) in enumerate(log["sets"]):
            label = cast(str, raw_label)
            code = label if label in catalog else "-"
            if number in note_only:
                code = "-"
            elif code == "-" and index < len(keys) and (key := keys[index]):
                recorded = format_code(cast(Sequence[str | None], key[2:]))
                if recorded in catalog:
                    code = recorded
            if label == code and code in catalog:
                label = catalog[code]["name_ru"] or label
            yield (
                (label or "Упражнение без названия", code),
                [
                    "" if reps is None else str(reps),
                    "" if weight is None else str(weight),
                ],
            )

    exercises: list[DraftRow] = [
        {"name": name, "code": code, "rest": "", "sets": [values for _, values in group]}
        for (name, code), group in groupby(rows(), key=lambda row: row[0])
    ]
    return log.get("program") or f"Тренировка {log['date']}", exercises


def schedule_programs(
    workspace: Workspace, slots: tuple[Slot, ...], filename: str | None = None
) -> tuple[dict[str, str], str | None]:
    calendar = workspace.calendar
    _, programs = plan.calendar_defaults(calendar)
    selected = None
    for name, path in workspace.library.templates().items():
        reference = path.stem if path.suffix == ".txt" else str(path)
        if reference not in programs:
            try:
                programs[reference] = calendar.load_program(reference)[0]
            except (OSError, ValueError):
                continue  # Only readable templates with set counts can be scheduled.
        if name == filename:
            selected = reference
    for slot in slots:
        programs.setdefault(slot.program, program_name(slot.program))
    return programs, selected


def schedule_choices(workspace: Workspace) -> tuple[list[int], dict[str, str], dict[str, str]]:
    calendar = workspace.calendar
    days, selected = plan.calendar_defaults(calendar)
    choices = selected.copy()
    for reference in [*workspace.library.list_programs(), *workspace.library.personal().values()]:
        ref = str(reference)
        if ref not in choices:
            try:
                choices[ref] = calendar.load_program(ref)[0]
            except ValueError:
                continue  # Numbered review templates cannot be scheduled.
    return days, selected, choices


def summaries(workspace: Workspace, paths: dict[str, Path]) -> Iterator[tuple[str, str, list[Exercise] | None]]:
    for filename, path in paths.items():
        try:
            name, exercises = workspace.library.load(str(path))
        except (OSError, ValueError):
            yield filename, path.stem, None
        else:
            yield filename, name, exercises
