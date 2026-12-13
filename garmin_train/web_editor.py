import json
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import date
from hashlib import sha256
from itertools import groupby
from sqlite3 import Error as SQLiteError

from garmin_train.activity import (
    assign_exercise,
    kg,
    parse_measurements,
    planned_measurements,
    propose,
    recorded_name,
)
from garmin_train.catalog import format_code, normalize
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
        raw = form.get(f"exercise-{number}", _display(default))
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


def _program_suggestion(root, templates, prior, rows, codes, catalog):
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
            planned = preview.exercises[choice - 1].code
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


def remember_corrections(root, before, after):
    """Record confirmed outcomes for known Garmin codes, never for unlabeled sets."""
    old, new = (state["sets"]["exerciseSets"] for state in (before, after))

    def identity(row):
        return tuple(row.get(key) for key in ("setType", "messageIndex", "startTime", "wktStepIndex"))

    if len(old) != len(new) or any(identity(a) != identity(b) for a, b in zip(old, new)):
        return
    catalog = files.exercise_catalog()
    pairs, changed = set(), set()
    for first, second in zip(old, new, strict=True):
        if first["setType"] != "ACTIVE":
            continue
        source, target = recorded_name(first), recorded_name(second)
        if source in catalog and source != "UNKNOWN":
            pairs.add((source, target if target in catalog else source))
            if target in catalog and target not in (source, "UNKNOWN"):
                changed.add(source)
    if not changed:
        return
    with files.training_database(root) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS editor_corrections (
            source TEXT NOT NULL,
            target TEXT NOT NULL,
            PRIMARY KEY (source, target)
        )""")
        db.executemany("INSERT OR IGNORE INTO editor_corrections (source, target) VALUES (?, ?)",
                       (pair for pair in pairs if pair[0] in changed))


def _history(root, prior, title, *, suggestions):
    with files.training_database(root) as db:
        previous = db.execute(
            """SELECT activity_id, date, details FROM workouts
               WHERE (date, activity_id) < (?, ?)
               ORDER BY (json_extract(details, '$.program') = ?) DESC, date DESC, activity_id DESC LIMIT 1""",
            (prior["date"], prior["activity_id"], title),
        ).fetchone()
        comparisons = defaultdict(list)
        previous_day = None
        if previous:
            ident, day, details = previous
            previous_day = date.fromisoformat(day)
            details = json.loads(details)
            keys = details.get("label_keys", ())
            note_only = set(details.get("note_only", ()))
            for position, payload in db.execute(
                "SELECT position, payload FROM workout_sets WHERE activity_id = ? ORDER BY position", (ident,),
            ):
                number, name, reps, weight, *_ = json.loads(payload)
                measures = _display(reps), _display(weight)
                comparisons["name", normalize(name or "")].append(measures)
                if number not in note_only:
                    code = format_code(keys[position][2:]) if position < len(keys) and keys[position] else name
                    if code:
                        comparisons["code", code].append(measures)
        remembered = {}
        if suggestions and db.execute("SELECT 1 FROM sqlite_master WHERE name = 'editor_corrections'").fetchone():
            remembered = dict(db.execute("""SELECT source, min(target) FROM editor_corrections
                                           GROUP BY source HAVING count(*) = 1"""))
    return previous_day, comparisons, remembered


def review_context(root, prior, rows, fields, program, templates):
    catalog = files.exercise_catalog()
    codes = {index: recorded_name(rows[index]) for index, _ in fields}
    title = program.name if program else prior.get("program", "")
    try:
        previous_day, previous, remembered = _history(root, prior, title, suggestions=program is None)
    except (ValueError, OSError, SQLiteError):
        # Optional comparison/history should not block a valid Garmin edit.
        previous_day, previous, remembered = None, {}, {}

    def group_key(field):
        index, _ = field
        choice = program.assignments[index] if program else None
        return choice if choice else codes[index]

    groups, occurrences = [], Counter()
    number = 0
    for key, group in groupby(fields, group_key):
        exercise = program.exercises[key - 1] if isinstance(key, int) else None
        if exercise:
            group_name = exercise.name
            match = "name", normalize(exercise.name)
            if match not in previous and exercise.code:
                match = "code", format_code(exercise.code)
        else:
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
                0 <= ex.get("probability", 100) < 70
                for ex in row.get("exercises") or () if ex.get("probability") is not None
            ):
                issues.append("неуверенное распознавание")
            if row.get("repetitionCount") in (None, 0):
                issues.append("не записаны повторы")
            if exercise and exercise.code and code and code != format_code(exercise.code):
                issues.append("метка отличается от программы")
            target = remembered.get(code)
            suggestion = exercise_option(target, catalog) if target != code and target in catalog else None
            if suggestion:
                issues.append("есть сохранённая замена")

            occurrence = occurrences[match]
            occurrences[match] += 1
            reviewed.append({"number": number, "index": index, "fields": displayed, "issues": issues,
                             "suggestion": suggestion, "previous": sets[occurrence] if occurrence < len(sets) else None,
                             "before": {"exercise": exercise_option(code, catalog),
                                        "reps": _display(row.get("repetitionCount")),
                                        "weight": _display(kg(row.get("weight")))}})
        groups.append({"name": group_name, "rows": reviewed})
    return {"review_activity_id": prior["activity_id"], "review_groups": groups, "previous_day": previous_day,
            "suggested_program": None if program else _program_suggestion(root, templates, prior, rows, codes, catalog)}
