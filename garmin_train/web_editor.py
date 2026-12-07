import json
from dataclasses import asdict, dataclass
from hashlib import sha256

from garmin_train.activity import (
    assign_exercise,
    kg,
    parse_measurements,
    planned_measurements,
    propose,
    recorded_name,
)
from garmin_train.programs import Exercise, parse_text_program, read_program_source
from garmin_train.progress import resolve_exercise
from garmin_train.repositories import files


@dataclass(frozen=True)
class ProgramPreview:
    filename: str
    name: str
    exercises: list[Exercise]
    assignments: dict[int, int | None]
    measurements: dict[int, dict[str, int | None]]
    skipped: list[tuple[int, int, int]]


def editor_version(before, prior, program=None):
    state = before["sets"]["exerciseSets"], before["description"], prior, program
    return sha256(json.dumps(state, sort_keys=True, default=asdict).encode()).hexdigest()


def preview_program(root, path, before):
    source = read_program_source(root, path)
    if isinstance(source, str):
        name, exercises, numbered = parse_text_program(source, path.stem, files.read_aliases(root))
    else:
        name, exercises = source
        numbered = None
    assignments = propose(before, exercises, numbered)
    measurements, skipped = planned_measurements(exercises, assignments)
    return ProgramPreview(path.name, name, exercises, assignments, measurements, skipped)


def submitted_assignments(program, form):
    assignments = {}
    for number, (index, default) in enumerate(program.assignments.items(), 1):
        raw = form.get(f"exercise-{number}", "" if default is None else str(default))
        try:
            choice = int(raw) if raw else None
            if choice is not None and not 0 <= choice <= len(program.exercises):
                raise ValueError
        except ValueError as exc:
            raise ValueError(f"Подход {number}: выбери упражнение из программы.") from exc
        assignments[index] = choice
    return assignments


def exercise_option(code, catalog):
    label = catalog.get(code, {}).get("name_ru")
    return f"{label} · {code}" if label else code


def working_fields(rows, catalog, program=None):
    fields = []
    for index, row in enumerate(rows):
        if row["setType"] != "ACTIVE":
            continue
        projected = row | program.measurements[index] if program and index in program.measurements else row
        fields.append((index, {"exercise": exercise_option(recorded_name(row), catalog),
                               "reps": _display(projected.get("repetitionCount")),
                               "weight": _display(kg(projected.get("weight")))}))
    return fields


def _display(value):
    return "" if value is None else str(value)


def _measurement(form, field, number, displayed, previous):
    current = form.get(f"{field}-{number}", displayed).strip()
    return "." if current == previous else current or "-"


def edited_sets(root, rows, fields, form, *, program=None):
    draft = rows.copy()
    for number, (index, displayed) in enumerate(fields, 1):
        row = rows[index]
        try:
            if program is None:
                exercise = form.get(f"exercise-{number}", displayed["exercise"]).strip()
                if exercise and exercise != displayed["exercise"]:
                    code = resolve_exercise(root, exercise.rsplit(" · ", 1)[-1])
                    if code is None:
                        raise ValueError("Выбери упражнение из каталога Garmin.")
                    row = assign_exercise(row, code)
            reps = _measurement(form, "reps", number, displayed["reps"], _display(row.get("repetitionCount")))
            weight = _measurement(form, "weight", number, displayed["weight"], _display(kg(row.get("weight"))))
            if changes := parse_measurements((reps, weight)):
                row = row | changes
        except (ValueError, ArithmeticError) as exc:
            raise ValueError(f"Подход {number}: {exc}") from exc
        draft[index] = row
    return draft
