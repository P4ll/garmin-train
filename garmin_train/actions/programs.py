from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path

from garmin_train.actions import plan
from garmin_train.actions.ports import Journal, Schedule
from garmin_train.actions.workspace import Library
from garmin_train.domain.activity import Measurements
from garmin_train.domain.catalog import format_code
from garmin_train.domain.plan import Slot
from garmin_train.domain.programs import Exercise, program_name


@dataclass(frozen=True)
class DraftRow:
    name: str
    code: str
    rest: str
    sets: list[tuple[str, str]]


def _measurements(row: Measurements) -> tuple[str, str]:
    reps = weight = ""
    if "repetitionCount" in row:
        reps = "-" if row["repetitionCount"] is None else str(row["repetitionCount"])
    if (raw_weight := row.get("weight")) is not None:
        weight = "-" if raw_weight == -1 else str(raw_weight / 1000)
    return reps, weight


def draft(exercises: Sequence[Exercise]) -> list[DraftRow]:
    rows = []
    for exercise in exercises:
        count = exercise.count
        assert count is not None  # The library loads programs with fixed set counts.
        rows.append(DraftRow(
            name=exercise.name,
            code=format_code(exercise.code) if exercise.code else "-",
            rest="" if exercise.rest_seconds is None else str(exercise.rest_seconds),
            sets=[_measurements(row) for row in exercise.measurements] if exercise.measurements else [("", "")] * count,
        ))
    return rows


def journal_draft(journal: Journal, ident: int) -> tuple[str, list[DraftRow]] | None:
    if (log := journal.read(ident)) is None:
        return None
    catalog = journal.catalog()
    note_only, keys = set(log.get("note_only") or ()), log.get("label_keys") or ()

    def rows() -> Iterator[tuple[tuple[str, str], tuple[str, str]]]:
        for index, (number, raw_label, reps, weight, _) in enumerate(log["sets"]):
            label = raw_label if isinstance(raw_label, str) else ""
            code = label if label in catalog else "-"
            if number in note_only:
                code = "-"
            elif code == "-" and index < len(keys) and (key := keys[index]):
                recorded = format_code([part for part in key[2:] if isinstance(part, str)])
                if recorded in catalog:
                    code = recorded
            if label == code and code in catalog:
                label = catalog[code]["name_ru"] or label
            yield (
                (label or "Упражнение без названия", code),
                ("" if reps is None else str(reps), "" if weight is None else str(weight)),
            )

    exercises = [
        DraftRow(name=name, code=code, rest="", sets=[values for _, values in group])
        for (name, code), group in groupby(rows(), key=lambda row: row[0])
    ]
    return log.get("program") or f"Тренировка {log['date']}", exercises


def schedule_programs(
    calendar: Schedule, library: Library, slots: tuple[Slot, ...], filename: str | None = None
) -> tuple[dict[str, str], str | None]:
    _, programs = plan.calendar_defaults(calendar, library)
    selected = None
    for name, path in library.templates().items():
        reference = path.stem if path.suffix == ".txt" else str(path)
        if reference not in programs:
            try:
                programs[reference] = library.load(reference)[0]
            except (OSError, ValueError):
                continue  # Only readable templates with set counts can be scheduled.
        if name == filename:
            selected = reference
    for slot in slots:
        programs.setdefault(slot.program, program_name(slot.program))
    return programs, selected


def schedule_choices(calendar: Schedule, library: Library) -> tuple[list[int], dict[str, str], dict[str, str]]:
    days, selected = plan.calendar_defaults(calendar, library)
    choices = selected.copy()
    for reference in [*library.list_programs(), *library.personal().values()]:
        ref = str(reference)
        if ref not in choices:
            try:
                choices[ref] = library.load(ref)[0]
            except ValueError:
                continue  # Numbered review templates cannot be scheduled.
    return days, selected, choices


def summaries(library: Library, paths: dict[str, Path]) -> Iterator[tuple[str, str, list[Exercise] | None]]:
    for filename, path in paths.items():
        try:
            name, exercises = library.load(str(path))
        except (OSError, ValueError):
            yield filename, path.stem, None
        else:
            yield filename, name, exercises
