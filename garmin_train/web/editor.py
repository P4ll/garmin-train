import json
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date
from hashlib import sha256
from itertools import groupby
from pathlib import Path
from sqlite3 import Error as SQLiteError
from typing import cast

from garmin_train.domain.activity import (
    ActivitySets,
    ActivityState,
    ExerciseSet,
    Measurements,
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
from garmin_train.repositories import files
from garmin_train.repositories.editor import editor_history, save_corrections
from garmin_train.repositories.journal import Journal
from garmin_train.repositories.programs import read_program_source


@dataclass(frozen=True)
class ProgramPreview:
    filename: str
    name: str
    exercises: list[Exercise]
    assignments: dict[int, int | None]
    measurements: dict[int, Measurements]
    skipped: list[tuple[int, int, int]]


def editor_version(before: ActivityState, prior: WorkoutLog, program: ProgramPreview | None = None) -> str:
    state = before["sets"]["exerciseSets"], before["description"], prior, program
    return sha256(json.dumps(state, sort_keys=True, default=asdict).encode()).hexdigest()


def preview_program(root: Path, path: Path, before: ActivitySets) -> ProgramPreview:
    source = read_program_source(root, str(path))
    if isinstance(source, str):
        name, exercises, numbered = parse_text_program(
            source, path.stem, files.read_aliases(root), files.exercise_catalog()
        )
    else:
        name, exercises = source
        numbered = None
    assignments = propose(before, exercises, numbered)
    measurements, skipped = planned_measurements(exercises, assignments)
    return ProgramPreview(path.name, name, exercises, assignments, measurements, skipped)


def submitted_assignments(program: ProgramPreview, form: Mapping[str, str]) -> dict[int, int | None]:
    assignments = {}
    for number, (index, default) in enumerate(program.assignments.items(), 1):
        raw = form.get(f"exercise-{number}", _display(default))
        try:
            choice = int(raw) if raw else None
            if choice is not None and not 0 <= choice <= len(program.exercises):
                raise ValueError
        except ValueError as exc:
            raise ValueError(f"Подход {number}: выбери упражнение из программы.") from exc
        assignments[index] = choice
    return assignments


def exercise_option(code: str, catalog: Catalog) -> str:
    label = catalog.get(code, {}).get("name_ru")
    return f"{label} · {code}" if label else code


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


def edited_sets(
    root: Path,
    rows: list[ExerciseSet],
    fields: list[tuple[int, dict[str, str]]],
    form: Mapping[str, str],
    *,
    program: ProgramPreview | None = None,
) -> list[ExerciseSet]:
    journal = Journal(root)
    draft = rows.copy()
    for number, (index, displayed) in enumerate(fields, 1):
        row = rows[index]
        try:
            if program is None:
                exercise = form.get(f"exercise-{number}", displayed["exercise"]).strip()
                if exercise and exercise != displayed["exercise"]:
                    code = resolve_exercise(
                        exercise.rsplit(" · ", 1)[-1], journal.catalog(), journal.read_aliases
                    )
                    if code is None:
                        raise ValueError("Выбери упражнение из каталога Garmin.")
                    row = assign_exercise(row, code)
            reps = _measurement(form, "reps", number, displayed["reps"], _display(row.get("repetitionCount")))
            weight = _measurement(form, "weight", number, displayed["weight"], _display(kg(row.get("weight"))))
            if changes := parse_measurements((reps, weight)):
                row = cast(ExerciseSet, row | changes)
        except (ValueError, ArithmeticError) as exc:
            raise ValueError(f"Подход {number}: {exc}") from exc
        draft[index] = row
    return draft


def _program_suggestion(
    root: Path,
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
            preview = preview_program(root, path, {"sets": {"exerciseSets": rows}})
        except (ValueError, OSError):
            continue
        if None in preview.assignments.values():
            continue
        same_title = bool(title and title == normalize(preview.name))
        matched = mismatched = 0
        for index, choice in preview.assignments.items():
            planned = preview.exercises[cast(int, choice) - 1].code
            if codes[index] in catalog and planned:
                if codes[index] == format_code(planned):
                    matched += 1
                else:
                    mismatched += 1
        counted = all(ex.count is not None for ex in preview.exercises)
        if not (same_title or matched or counted and not mismatched):
            continue
        score = same_title, matched, -mismatched, counted
        if best is None or score > best:
            best, suggestion = score, {"filename": filename, "name": preview.name}
        elif score == best:
            suggestion = None
    return suggestion


def remember_corrections(root: Path, before: ActivitySets, after: ActivitySets) -> None:
    """Record confirmed outcomes for known Garmin codes, never for unlabeled sets."""
    old, new = (state["sets"]["exerciseSets"] for state in (before, after))

    def identity(row: ExerciseSet) -> tuple[str | None, int | None, str | None, int | None]:
        return row.get("setType"), row.get("messageIndex"), row.get("startTime"), row.get("wktStepIndex")

    if len(old) != len(new) or any(identity(a) != identity(b) for a, b in zip(old, new)):
        return
    catalog = files.exercise_catalog()
    pairs, changed = set(), set()
    for first, second in zip(old, new, strict=True):
        if first["setType"] != ACTIVE_SET:
            continue
        source, target = recorded_name(first), recorded_name(second)
        if source in catalog and source != "UNKNOWN":
            if target not in catalog:
                target = source
            pairs.add((source, target))
            if target not in (source, "UNKNOWN"):
                changed.add(source)
    if changed:
        save_corrections(root, (pair for pair in pairs if pair[0] in changed))


def _history(
    root: Path, prior: WorkoutLog, title: str, *, suggestions: bool
) -> tuple[date | None, dict[tuple[str, str], list[tuple[str, str]]], dict[str, str]]:
    log, remembered = editor_history(root, prior, title, suggestions=suggestions)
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


def review_context(
    root: Path,
    prior: WorkoutLog,
    rows: list[ExerciseSet],
    fields: list[tuple[int, dict[str, str]]],
    program: ProgramPreview | None,
    templates: dict[str, Path],
) -> dict[str, object]:
    catalog = files.exercise_catalog()
    codes = {index: recorded_name(rows[index]) for index, _ in fields}
    title = program.name if program else prior.get("program", "")
    try:
        previous_day, previous, remembered = _history(root, prior, title, suggestions=program is None)
    except (ValueError, OSError, SQLiteError):
        # Optional comparison/history should not block a valid Garmin edit.
        previous_day, previous, remembered = None, {}, {}

    def group_key(field: tuple[int, dict[str, str]]) -> int | str:
        index, _ = field
        choice = program.assignments[index] if program else None
        return choice or codes[index]

    groups = []
    occurrences: Counter[tuple[str, str]] = Counter()
    number = 0
    for key, group in groupby(fields, group_key):
        if isinstance(key, int):
            exercise = cast(ProgramPreview, program).exercises[key - 1]
            group_name = exercise.name
            match = "name", normalize(exercise.name)
            if match not in previous and exercise.code:
                match = "code", format_code(exercise.code)
        else:
            exercise = None
            group_name = catalog.get(key, {}).get("name_ru") or key or "Без метки Garmin"
            match = "code", key
        sets = previous.get(match, ())
        reviewed = []
        for index, displayed in group:
            number += 1
            row, code = rows[index], codes[index]
            issues = []
            if program and program.assignments[index] is None:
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
            target = remembered.get(code)
            suggestion = (
                exercise_option(target, catalog)
                if target is not None and target != code and target in catalog
                else None
            )
            if suggestion:
                issues.append("есть сохранённая замена")

            occurrence = occurrences[match]
            occurrences[match] += 1
            reviewed.append(
                {
                    "number": number,
                    "index": index,
                    "fields": displayed,
                    "issues": issues,
                    "suggestion": suggestion,
                    "previous": sets[occurrence] if occurrence < len(sets) else None,
                    "before": {
                        "exercise": exercise_option(code, catalog),
                        "reps": _display(row.get("repetitionCount")),
                        "weight": _display(kg(row.get("weight"))),
                    },
                }
            )
        groups.append({"name": group_name, "rows": reviewed})
    return {
        "review_activity_id": prior["activity_id"],
        "review_groups": groups,
        "previous_day": previous_day,
        "suggested_program": None
        if program
        else _program_suggestion(root, templates, prior, rows, codes, catalog),
    }
