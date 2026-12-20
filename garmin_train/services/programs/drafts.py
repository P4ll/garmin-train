from collections.abc import Iterator, Sequence
from dataclasses import replace
from typing import cast

from garmin_train.i18n import tr
from garmin_train.models.activity import ACTIVE_SET, ActivityState, ExerciseSet
from garmin_train.models.exercise import ExerciseCode, Measurements
from garmin_train.models.program import Program
from garmin_train.services.ports import Journal
from garmin_train.services.programs.catalog import (
    ExerciseCatalog,
    format_code,
    normalize,
    parse_code,
)
from garmin_train.services.programs.program_format import parse_text_program
from garmin_train.services.workouts.edits import recorded_label
from garmin_train.services.workouts.workouts import (
    apply_program,
    assign_exercise,
    kg,
    parse_integer,
    parse_measurements,
    planned_measurements,
    propose,
    recorded_name,
)


class RecordedDraft:
    def __init__(self, before: ActivityState, journal: Journal) -> None:
        self.catalog = ExerciseCatalog(journal.read_aliases(), journal.catalog())
        self.original = before["sets"]["exerciseSets"]
        self.active = [i for i, row in enumerate(self.original) if row["setType"] == ACTIVE_SET]
        self.rows = self.original.copy()

    def preview(self, name_key: str) -> Iterator[tuple[bool, float | None, float | None, str]]:
        for i in self.active:
            row = self.rows[i]
            label = recorded_label(row, name_key, self.catalog.entries)
            yield row != self.original[i], row.get("repetitionCount"), kg(row.get("weight")), label

    def measure(self, selected: set[int], values: Sequence[str]) -> None:
        changes = parse_measurements(values)
        for number in selected:
            i = self.active[number]
            self.rows[i] = cast(ExerciseSet, self.rows[i] | changes)

    def assign(self, selected: set[int], code: ExerciseCode) -> None:
        for number in selected:
            i = self.active[number]
            self.rows[i] = assign_exercise(self.rows[i], code)


class ProgramDraft:
    def __init__(self, before: ActivityState, journal: Journal, program: str | Program, title: str) -> None:
        self.before = before
        self.journal = journal
        numbered = None
        if isinstance(program, str):
            self.name, self.exercises, numbered = parse_text_program(
                program, title, journal.read_aliases(), journal.catalog()
            )
        else:
            self.name, self.exercises = program
        self.numbered = numbered is not None
        self.assignments = propose(before, self.exercises, numbered)
        self.indices = list(self.assignments)
        self.manual: dict[int, Measurements] = {}
        self.alias_updates: dict[str, str] = {}
        self.original = before["sets"]["exerciseSets"]
        self.rows = self.original

    def labels(self) -> Iterator[tuple[str, int | None, str | None]]:
        for exercise in self.exercises:
            code = format_code(exercise.code) if exercise.code else None
            yield exercise.name, None if self.numbered else exercise.count, code

    def project(self) -> list[tuple[int, int, int]]:
        self.rows = self.original
        planned, skipped = planned_measurements(self.exercises, self.assignments)
        for i in self.indices:
            changes = planned.get(i)
            if i in self.manual:
                changes = changes | self.manual[i] if changes else self.manual[i]
            if changes:
                if self.rows is self.original:
                    self.rows = self.original.copy()
                self.rows[i] = cast(ExerciseSet, self.original[i] | changes)
        return skipped

    def preview(self) -> Iterator[tuple[str, str, float | None, float | None, float | None, float | None]]:
        for i, choice in self.assignments.items():
            row, edited = self.original[i], self.rows[i]
            if choice is None:
                name = "?"
            else:
                name = self.exercises[choice - 1].name if choice else tr("keep Garmin label")
            yield (
                recorded_name(row), name, row.get("repetitionCount"), edited.get("repetitionCount"),
                kg(row.get("weight")), kg(edited.get("weight")),
            )

    def set_code(self, number: str, raw: str, error: str) -> None:
        choice = parse_integer(number, error)
        if not 1 <= choice <= len(self.exercises):
            raise ValueError(tr(error))
        code = parse_code(raw, tr("Exercise {number}", number=choice), self.journal.catalog())
        exercise = self.exercises[choice - 1]
        self.alias_updates[normalize(exercise.name)] = format_code(code)
        self.exercises[choice - 1] = replace(exercise, code=code)

    def assign(self, selected: set[int], values: list[str], error: str) -> None:
        choice = parse_integer(values[0], error)
        if not 0 <= choice <= len(self.exercises):
            raise ValueError(tr("No such set or exercise; see show."))
        if changes := parse_measurements(values[1:]):
            self.manual.setdefault(self.indices[next(iter(selected))], {}).update(changes)
        for number in selected:
            self.assignments[self.indices[number]] = choice

    def apply(self) -> tuple[ActivityState, list[str]]:
        return apply_program(self.before, self.rows, self.assignments, self.exercises)
