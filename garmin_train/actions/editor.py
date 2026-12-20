import json
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date
from functools import cached_property
from hashlib import sha256
from itertools import groupby
from pathlib import Path
from typing import Annotated, TypedDict, cast

from pydantic import BeforeValidator, Field, TypeAdapter

from garmin_train.actions.catalog import exercise_option
from garmin_train.actions.edits import (
    SaveReporter,
    read_edit_activity,
    save_recorded_edits,
    save_update,
)
from garmin_train.actions.ports import ActivityEditor, Journal
from garmin_train.actions.workspace import Workspace
from garmin_train.domain.activity import (
    ActivitySets,
    ActivityState,
    ExerciseSet,
    Measurements,
    apply_program,
    assign_exercise,
    kg,
    parse_measurements,
    planned_measurements,
    propose,
    recorded_name,
)
from garmin_train.domain.catalog import Catalog, format_code, normalize
from garmin_train.domain.constants.activity import ACTIVE_SET
from garmin_train.domain.programs import Exercise, parse_text_program
from garmin_train.domain.progress import resolve_exercise
from garmin_train.domain.workout import WorkoutLog
from garmin_train.errors import InputError, StorageError


@dataclass(frozen=True)
class ProgramPreview:
    filename: str
    name: str
    exercises: list[Exercise]
    assignments: dict[int, int | None]
    measurements: dict[int, Measurements]
    skipped: list[tuple[int, int, int]]


class InvalidEdit(InputError):
    pass


class ReviewedSet(TypedDict):
    number: int
    index: int
    fields: dict[str, str]
    issues: list[str]
    suggestion: str | None
    previous: tuple[str, str] | None
    before: dict[str, str]


class ReviewGroup(TypedDict):
    name: str
    rows: list[ReviewedSet]


class EditReview(TypedDict):
    review_activity_id: int
    review_groups: list[ReviewGroup]
    previous_day: date | None
    suggested_program: dict[str, str] | None


@dataclass(frozen=True)
class WorkoutEdit:
    workspace: Workspace
    activity_id: int
    prior: WorkoutLog
    templates: dict[str, Path]
    repository: ActivityEditor
    workout: tuple[str, date, ActivityState]
    program: ProgramPreview | None
    version: str

    @property
    def day(self) -> date:
        return self.workout[1]

    @property
    def before(self) -> ActivityState:
        return self.workout[2]

    @cached_property
    def fields(self) -> list[tuple[int, dict[str, str]]]:
        return working_fields(self.before["sets"]["exerciseSets"], self.workspace.journal.catalog(), self.program)

    def review(self) -> EditReview:
        return review_context(
            self.workspace, self.prior, self.before["sets"]["exerciseSets"], self.fields, self.program, self.templates
        )

    def save(self, form: Mapping[str, str], report: SaveReporter) -> ActivitySets:
        rows = self.before["sets"]["exerciseSets"]
        try:
            edited = edited_sets(self.workspace.journal, rows, self.fields, form, program=self.program)
            if self.program:
                after, names = submit_program(self.before, edited, self.program, form)
        except ValueError as exc:
            raise InvalidEdit(str(exc)) from exc

        if self.program:
            save_update(
                self.repository, self.workspace.journal, self.activity_id, self.before, after,
                day=self.day, program=self.program.name, names=names, prior=self.prior, report=report,
            )
            return after
        if not save_recorded_edits(
            self.repository, self.workspace.journal, self.activity_id, self.workout, edited, self.prior, report=report
        ):
            report("Изменений нет.")
        return {"sets": {"exerciseSets": edited}}


def open_workout(workspace: Workspace, activity_id: int, filename: str | None) -> WorkoutEdit | None:
    prior = workspace.journal.read(activity_id)
    if prior is None:
        return None
    templates = workspace.library.templates()
    if filename and filename not in templates:
        raise InputError("Выбери программу из папки programs/.")
    repository = workspace.garmin.connect()
    workout = read_edit_activity(repository, activity_id)
    before = workout[2]
    program = preview_program(workspace, templates[filename], before) if filename else None
    version = editor_version(before, prior, program)
    return WorkoutEdit(workspace, activity_id, prior, templates, repository, workout, program, version)


def editor_version(before: ActivityState, prior: WorkoutLog, program: ProgramPreview | None = None) -> str:
    state = before["sets"]["exerciseSets"], before["description"], prior, program
    return sha256(json.dumps(state, sort_keys=True, default=asdict).encode()).hexdigest()


def preview_program(workspace: Workspace, path: Path, before: ActivitySets) -> ProgramPreview:
    source = workspace.library.source(str(path))
    if isinstance(source, str):
        name, exercises, numbered = parse_text_program(
            source, path.stem, workspace.journal.read_aliases(), workspace.journal.catalog()
        )
    else:
        name, exercises = source
        numbered = None
    assignments = propose(before, exercises, numbered)
    measurements, skipped = planned_measurements(exercises, assignments)
    return ProgramPreview(path.name, name, exercises, assignments, measurements, skipped)


_EXERCISE_INDEX: TypeAdapter[int] = TypeAdapter(Annotated[int, BeforeValidator(int), Field(ge=0)])


def submit_program(
    before: ActivityState, rows: list[ExerciseSet], program: ProgramPreview, form: Mapping[str, str]
) -> tuple[ActivityState, list[str]]:
    assignments = {}
    for number, (index, default) in enumerate(program.assignments.items(), 1):
        raw = form.get(f"exercise-{number}", _display(default))
        try:
            choice = _EXERCISE_INDEX.validate_python(raw) if raw else None
            if choice is not None and choice > len(program.exercises):
                raise ValueError
        except ValueError:
            raise InvalidEdit(f"Подход {number}: выбери упражнение из программы.") from None
        assignments[index] = choice
    return apply_program(before, rows, assignments, program.exercises)


def working_fields(
    rows: list[ExerciseSet], catalog: Catalog, program: ProgramPreview | None = None
) -> list[tuple[int, dict[str, str]]]:
    fields = []
    for index, row in enumerate(rows):
        if row["setType"] != ACTIVE_SET:
            continue
        projected = (
            cast(ExerciseSet, row | program.measurements[index])
            if program and index in program.measurements
            else row
        )
        fields.append(
            (
                index,
                {
                    "exercise": exercise_option(recorded_name(row), catalog),
                    "reps": _display(projected.get("repetitionCount")),
                    "weight": _display(kg(projected.get("weight"))),
                },
            )
        )
    return fields


def _display(value: object) -> str:
    return "" if value is None else str(value)


def _measurement(form: Mapping[str, str], field: str, number: int, displayed: str, previous: str) -> str:
    current = form.get(f"{field}-{number}", displayed).strip()
    return "." if current == previous else current or "-"


def _assign_selected(row: ExerciseSet, exercise: str, journal: Journal) -> ExerciseSet:
    code = resolve_exercise(exercise.rsplit(" · ", 1)[-1], journal.catalog(), journal.read_aliases)
    if code is None:
        raise ValueError("Выбери упражнение из каталога Garmin.")
    return assign_exercise(row, code)


def edited_sets(
    journal: Journal,
    rows: list[ExerciseSet],
    fields: list[tuple[int, dict[str, str]]],
    form: Mapping[str, str],
    *,
    program: ProgramPreview | None = None,
) -> list[ExerciseSet]:
    draft = rows.copy()
    for number, (index, displayed) in enumerate(fields, 1):
        row = rows[index]
        try:
            if program is None:
                exercise = form.get(f"exercise-{number}", displayed["exercise"]).strip()
                if exercise and exercise != displayed["exercise"]:
                    row = _assign_selected(row, exercise, journal)
            reps = _measurement(form, "reps", number, displayed["reps"], _display(row.get("repetitionCount")))
            weight = _measurement(form, "weight", number, displayed["weight"], _display(kg(row.get("weight"))))
            if changes := parse_measurements((reps, weight)):
                row = cast(ExerciseSet, row | changes)
        except (ValueError, ArithmeticError) as exc:
            raise ValueError(f"Подход {number}: {exc}") from exc
        draft[index] = row
    return draft


def _program_score(
    preview: ProgramPreview, title: str, codes: dict[int, str], catalog: Catalog
) -> tuple[bool, int, int, bool] | None:
    same_title = bool(title and title == normalize(preview.name))
    matched = mismatched = 0
    for index, choice in preview.assignments.items():
        if choice is None:
            return None
        planned = preview.exercises[choice - 1].code
        if codes[index] not in catalog or not planned:
            continue
        if codes[index] == format_code(planned):
            matched += 1
        else:
            mismatched += 1
    counted = all(ex.count is not None for ex in preview.exercises)
    if not (same_title or matched or counted and not mismatched):
        return None
    return same_title, matched, -mismatched, counted


def _program_suggestion(
    workspace: Workspace,
    templates: dict[str, Path],
    prior: WorkoutLog,
    rows: list[ExerciseSet],
    codes: dict[int, str],
    catalog: Catalog,
) -> dict[str, str] | None:
    if not codes:
        return None
    title = normalize(prior.get("program") or "")
    best, suggestion = None, None
    for filename, path in templates.items():
        try:
            preview = preview_program(workspace, path, {"sets": {"exerciseSets": rows}})
        except (ValueError, OSError, StorageError):
            continue
        score = _program_score(preview, title, codes, catalog)
        if score is None:
            continue
        if best is None or score > best:
            best, suggestion = score, {"filename": filename, "name": preview.name}
        elif score == best:
            suggestion = None
    return suggestion


def remember_corrections(workspace: Workspace, before: ActivitySets, after: ActivitySets) -> None:
    """Record confirmed outcomes for known Garmin codes, never for unlabeled sets."""
    old, new = (state["sets"]["exerciseSets"] for state in (before, after))

    def identity(row: ExerciseSet) -> tuple[str | None, int | None, str | None, int | None]:
        return row.get("setType"), row.get("messageIndex"), row.get("startTime"), row.get("wktStepIndex")

    if len(old) != len(new) or any(identity(a) != identity(b) for a, b in zip(old, new)):
        return
    catalog = workspace.journal.catalog()
    pairs, changed = set(), set()
    for first, second in zip(old, new, strict=True):
        if first["setType"] != ACTIVE_SET:
            continue
        source, target = recorded_name(first), recorded_name(second)
        if source == "UNKNOWN" or source not in catalog:
            continue
        if target not in catalog:
            target = source
        pairs.add((source, target))
        if target not in (source, "UNKNOWN"):
            changed.add(source)
    if changed:
        workspace.save_corrections(pair for pair in pairs if pair[0] in changed)


def _history(
    workspace: Workspace, prior: WorkoutLog, title: str, *, suggestions: bool
) -> tuple[date | None, dict[tuple[str, str], list[tuple[str, str]]], dict[str, str]]:
    log, remembered = workspace.editor_history(prior, title, suggestions)
    comparisons: defaultdict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    if not log:
        return None, comparisons, remembered
    keys = log.get("label_keys", ())
    note_only = set(log.get("note_only", ()))
    for position, (number, label, reps, weight, *_) in enumerate(log["sets"]):
        name = cast(str | None, label)
        measures = _display(reps), _display(weight)
        comparisons["name", normalize(name or "")].append(measures)
        if number not in note_only:
            key = keys[position] if position < len(keys) else None
            code = format_code(cast(Sequence[str | None], key[2:])) if key else name
            if code:
                comparisons["code", code].append(measures)
    return date.fromisoformat(log["date"]), comparisons, remembered


type _Match = tuple[str, str]
type _Comparisons = dict[_Match, list[tuple[str, str]]]


def _group_details(
    key: int | str, program: ProgramPreview | None, catalog: Catalog, previous: _Comparisons
) -> tuple[str, Exercise | None, _Match]:
    if isinstance(key, str):
        name = catalog.get(key, {}).get("name_ru") or key or "Без метки Garmin"
        return name, None, ("code", key)
    assert program is not None
    exercise = program.exercises[key - 1]
    match = "name", normalize(exercise.name)
    if match not in previous and exercise.code:
        match = "code", format_code(exercise.code)
    return exercise.name, exercise, match


def _issues(row: ExerciseSet, code: str, catalog: Catalog, exercise: Exercise | None, unassigned: bool) -> list[str]:
    issues = []
    if unassigned:
        issues.append("не назначено в программе")
    if not code:
        issues.append("нет метки Garmin")
    elif code not in catalog or code == "UNKNOWN":
        issues.append("неизвестная метка Garmin")
    elif len(row.get("exercises") or ()) > 1 or any(
        0 <= confidence < 70
        for ex in row.get("exercises") or ()
        if (confidence := ex.get("probability")) is not None
    ):
        issues.append("неуверенное распознавание")
    if row.get("repetitionCount") in (None, 0):
        issues.append("не записаны повторы")
    if exercise and exercise.code and code and code != format_code(exercise.code):
        issues.append("метка отличается от программы")
    return issues


@dataclass(frozen=True)
class _Comparison:
    rows: list[ExerciseSet]
    codes: dict[int, str]
    catalog: Catalog
    program: ProgramPreview | None
    previous: _Comparisons
    remembered: dict[str, str]

    def group_key(self, field: tuple[int, dict[str, str]]) -> int | str:
        index, _ = field
        choice = self.program.assignments[index] if self.program else None
        return choice or self.codes[index]

    def review_set(
        self, number: int, index: int, displayed: dict[str, str], exercise: Exercise | None,
        previous: tuple[str, str] | None,
    ) -> ReviewedSet:
        row, code = self.rows[index], self.codes[index]
        unassigned = self.program is not None and self.program.assignments[index] is None
        issues = _issues(row, code, self.catalog, exercise, unassigned)
        target = self.remembered.get(code, code)
        suggestion = None
        if target != code and target in self.catalog:
            suggestion = exercise_option(target, self.catalog)
            if suggestion:
                issues.append("есть сохранённая замена")
        return {
            "number": number,
            "index": index,
            "fields": displayed,
            "issues": issues,
            "suggestion": suggestion,
            "previous": previous,
            "before": {
                "exercise": exercise_option(code, self.catalog),
                "reps": _display(row.get("repetitionCount")),
                "weight": _display(kg(row.get("weight"))),
            },
        }

    def groups(self, fields: list[tuple[int, dict[str, str]]]) -> list[ReviewGroup]:
        groups: list[ReviewGroup] = []
        occurrences: Counter[_Match] = Counter()
        number = 0
        for key, group in groupby(fields, self.group_key):
            name, exercise, match = _group_details(key, self.program, self.catalog, self.previous)
            sets = self.previous.get(match, ())
            reviewed = []
            for index, displayed in group:
                number += 1
                occurrence = occurrences[match]
                occurrences[match] += 1
                previous = sets[occurrence] if occurrence < len(sets) else None
                reviewed.append(self.review_set(number, index, displayed, exercise, previous))
            groups.append({"name": name, "rows": reviewed})
        return groups


def review_context(
    workspace: Workspace,
    prior: WorkoutLog,
    rows: list[ExerciseSet],
    fields: list[tuple[int, dict[str, str]]],
    program: ProgramPreview | None,
    templates: dict[str, Path],
) -> EditReview:
    catalog = workspace.journal.catalog()
    codes = {index: recorded_name(rows[index]) for index, _ in fields}
    title = program.name if program else prior.get("program", "")
    history_errors: tuple[type[Exception], ...] = (ValueError, OSError, *workspace.journal.errors)
    try:
        previous_day, previous, remembered = _history(workspace, prior, title, suggestions=program is None)
    except history_errors:
        # Optional comparison/history should not block a valid Garmin edit.
        previous_day, previous, remembered = None, {}, {}

    comparison = _Comparison(rows, codes, catalog, program, previous, remembered)
    return {
        "review_activity_id": prior["activity_id"],
        "review_groups": comparison.groups(fields),
        "previous_day": previous_day,
        "suggested_program": None
        if program
        else _program_suggestion(workspace, templates, prior, rows, codes, catalog),
    }
