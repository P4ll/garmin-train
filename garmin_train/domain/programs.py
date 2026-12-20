import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import PurePath
from typing import cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from garmin_train.domain.activity import Measurements, SetRanges, parse_measurements
from garmin_train.domain.catalog import (
    Catalog,
    ExerciseCode,
    format_code,
    normalize,
    parse_code,
)
from garmin_train.domain.constants.activity import NOTE_END, NOTE_START
from garmin_train.domain.constants.programs import SET_COUNT, SET_INDEX, TAGGED_SET
from garmin_train.errors import InputError
from garmin_train.i18n import tr


@dataclass(frozen=True)
class Exercise:
    name: str
    count: int | None
    code: ExerciseCode | None
    measurements: tuple[Measurements, ...] | None = None
    rest_seconds: int | None = None


def is_warmup(exercise: Exercise) -> bool:
    return (exercise.code is not None and exercise.code[0] == "WARM_UP") or normalize(exercise.name) in {
        "warm up", "разминка", "warmup"
    }


def _matching_codes(keys: set[str], aliases: Mapping[str, str], catalog: Catalog) -> dict[str, ExerciseCode]:
    codes = {key: parse_code(aliases[key], key, catalog) for key in keys & aliases.keys()}
    wanted = keys - codes.keys()
    if not wanted:
        return codes
    matches: dict[str, set[str]] = {}
    for code, row in catalog.items():
        for label in (row["name_ru"], row["garmin_en"], *row["aliases"].split("|")):
            key = normalize(label)
            if key in wanted:
                matches.setdefault(key, set()).add(code)
    codes.update(
        (key, parse_code(next(iter(options)), key, catalog))
        for key, options in matches.items()
        if len(options) == 1
    )
    return codes


@dataclass(frozen=True)
class _TextLine:
    name: str
    count: int | None
    code: ExerciseCode | None
    key: str | None
    ref: str | None


def _parse_text_line(line: str, number: int, catalog: Catalog) -> _TextLine:
    ref = None
    count: int | None
    if tagged := TAGGED_SET.fullmatch(line):
        name, raw_count, raw = tagged.groups()
        count, key = int(raw_count), None
        code = None if raw == "-" else parse_code(raw, tr("Exercise {number}", number=number), catalog)
    else:
        line = re.sub(r"^[-*•]\s+", "", line)
        index = SET_INDEX.match(line)
        if index:
            line = line[index.end() :]
        match = SET_COUNT.search(line)
        count = int(match["bare"] or match["count"]) if match else None
        # A single index before a counted exercise is just a list number.
        if index and (index["group"] or count is None):
            ref = index["group"] or index["single"]
        if not index and not match and re.match(r"^\d+\s", line):
            raise InputError("Line {number}: write a single set number as '1.' or add a set count.", number=number)
        name = line[: match.start()].strip() if match else line
        key, code = normalize(name), None
    if NOTE_START in name or NOTE_END in name or (key is not None and (not key or name.startswith("#"))):
        raise InputError("Line {number}: an exercise name is required.", number=number)
    if count == 0:
        raise InputError("Line {number}: the set count must be greater than zero.", number=number)
    return _TextLine(name, count, code, key, ref)


def _numbered_sets(lines: Sequence[_TextLine]) -> list[list[tuple[int, int]]] | None:
    if not any(line.ref for line in lines):
        return None
    if any(line.count is not None for line in lines):
        raise InputError("Do not mix recorded set numbers with set counts in a TXT program.")
    if not all(line.ref for line in lines):
        raise InputError("Specify set numbers on every line of a numbered program.")

    numbered = []
    for line in lines:
        assert line.ref is not None
        ranges = []
        for token in line.ref.split(","):
            bounds = re.split(r"[-–—]", token)
            first, last = int(bounds[0]), int(bounds[-1])
            if len(bounds) > 2 or not 1 <= first <= last:
                raise InputError("Invalid set number or range: {token}.", token=token.strip())
            ranges.append((first, last))
        numbered.append(ranges)
    return numbered


def parse_text_program(
    text: str, title: str, aliases: Mapping[str, str], catalog: Catalog
) -> tuple[str, list[Exercise], list[list[tuple[int, int]]] | None]:
    lines = [line for line in map(str.strip, text.splitlines()) if line]
    if lines and re.match(r"^#+\s", lines[0]):
        title = lines.pop(0).lstrip("#").strip()
    if not lines:
        raise InputError("The program is empty. Enter one exercise per line.")

    parsed = [_parse_text_line(line, number, catalog) for number, line in enumerate(lines, 1)]
    numbered = _numbered_sets(parsed)
    codes = _matching_codes({line.key for line in parsed if line.key is not None}, aliases, catalog)
    exercises = [
        Exercise(line.name, line.count, line.code if line.key is None else codes.get(line.key))
        for line in parsed
    ]
    return title, exercises, numbered


def require_set_counts(exercises: Iterable[Exercise]) -> None:
    if any(exercise.count is None or exercise.count < 1 for exercise in exercises):
        raise InputError("The coach needs a program with fixed set counts.")


class _ProgramExercise(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    sets: int = Field(gt=0)
    garmin: str | None = None
    rest_seconds: int | None = Field(default=None, ge=0)
    reps: list[object] | None = None
    weight_kg: list[object] | None = None


class _ProgramFile(BaseModel):
    name: str = Field(pattern=r"\S")
    exercises: list[_ProgramExercise] = Field(min_length=1)


def _planned_measurements(entry: _ProgramExercise, exercise: str) -> tuple[Measurements, ...] | None:
    reps, weights, count = entry.reps, entry.weight_kg, entry.sets
    if reps is None and weights is None:
        return None
    for field, values in (("reps", reps), ("weight_kg", weights)):
        if values is not None and len(values) != count:
            raise InputError("{exercise}: {field} must contain one value per set.", exercise=exercise, field=field)
    changes = []
    for index in range(count):
        rep = reps[index] if reps is not None else "."
        weight = weights[index] if weights is not None else "."
        try:
            if type(rep) is not int and rep not in (".", "-"):
                raise InputError("Reps must be an integer.")
            if type(weight) not in (int, float, Decimal) and weight not in (".", "-"):
                raise InputError("Weight must be a number in kg.")
            changes.append(parse_measurements((str(rep), str(weight))))
        except (ValueError, ArithmeticError) as exc:
            raise InputError("{exercise}, set {number}: {error}", exercise=exercise, number=index + 1, error=exc) from exc
    return tuple(changes) if any(changes) else None


def _toml_exercise(block: _ProgramExercise, number: int, catalog: Catalog) -> tuple[Exercise, str | None]:
    exercise = tr("Exercise {number}", number=number)
    label, raw = block.name, block.garmin
    if label is not None and (
        not label.strip() or len(label.splitlines()) != 1 or NOTE_START in label or NOTE_END in label
    ):
        raise InputError("Exercise {number}: name must be a non-empty single line.", number=number)
    code = parse_code(raw, exercise, catalog) if raw not in (None, "-") else None
    if label is None:
        if code is None:
            raise InputError("{exercise}: specify name or a Garmin code.", exercise=exercise)
        identifier = format_code(code)
        label = catalog[identifier]["garmin_en"] or identifier
    label = label.strip()
    key = normalize(label) if raw is None else None
    measurements = _planned_measurements(block, exercise)
    return Exercise(label, block.sets, code, measurements, block.rest_seconds), key


def _program_error(exc: ValidationError) -> InputError:
    errors = exc.errors(include_input=False)
    loc = errors[0]["loc"]
    if len(loc) < 2 or not isinstance(loc[1], int):
        return InputError("The program requires a name and at least one [[exercises]] block.")
    number = loc[1] + 1
    if len(loc) == 2:
        return InputError("Exercise {number}: an [[exercises]] block is required.", number=number)
    unknown = sorted(str(e["loc"][2]) for e in errors if e["type"] == "extra_forbidden" and e["loc"][:2] == loc[:2])
    if unknown:
        return InputError("Exercise {number}: unknown TOML fields: {fields}.", number=number, fields=", ".join(unknown))
    exercise = tr("Exercise {number}", number=number)
    field = loc[2]
    if field == "sets":
        return InputError("Exercise {number}: sets must be a positive integer.", number=number)
    if field == "rest_seconds":
        return InputError("{exercise}: rest_seconds must be a non-negative integer.", exercise=exercise)
    if field == "garmin":
        return InputError("{where}: the Garmin code must be a string.", where=exercise)
    if field in ("reps", "weight_kg"):
        return InputError("{exercise}: {field} must contain one value per set.", exercise=exercise, field=field)
    return InputError("Exercise {number}: name must be a non-empty single line.", number=number)


def parse_toml_program(data: Mapping[str, object], catalog: Catalog) -> tuple[str, list[Exercise], dict[int, str]]:
    try:
        program = _ProgramFile.model_validate(data, strict=True)
    except ValidationError as exc:
        raise _program_error(exc) from None
    exercises: list[Exercise] = []
    keys: dict[int, str] = {}
    for number, entry in enumerate(program.exercises, 1):
        exercise, key = _toml_exercise(entry, number, catalog)
        if key:
            keys[len(exercises)] = key
        exercises.append(exercise)
    return program.name.strip(), exercises, keys


def resolve_codes(
    exercises: Iterable[Exercise], keys: Mapping[int, str], aliases: Mapping[str, str], catalog: Catalog
) -> list[Exercise]:
    codes = _matching_codes(set(keys.values()), aliases, catalog)
    return [
        replace(exercise, code=codes[key])
        if (key := keys.get(index)) in codes
        else exercise
        for index, exercise in enumerate(exercises)
    ]


def program_name(reference: str) -> str:
    path = PurePath(reference)
    return path.stem if path.suffix.lower() in (".txt", ".toml") else reference


def ordered_exercises(exercises: list[Exercise], numbered: SetRanges | None) -> list[Exercise]:
    if numbered is None:
        for exercise in exercises:
            if exercise.count is None:
                raise InputError("Add a set count for {exercise!r} before converting to TOML.", exercise=exercise.name)
        return exercises

    ordered = []
    next_set, previous = 1, None
    for first, last, index in sorted(
        (first, last, index) for index, ranges in enumerate(numbered) for first, last in ranges
    ):
        if first != next_set:
            raise InputError("To convert to TOML, set numbers must cover 1 through the last set exactly once.")
        count = last - first + 1
        if index == previous:
            previous_count = ordered[-1].count
            assert previous_count is not None
            ordered[-1] = replace(ordered[-1], count=previous_count + count)
        else:
            ordered.append(replace(exercises[index], count=count))
        next_set, previous = last + 1, index
    return ordered


def _toml_string(value: str) -> str:
    # TOML also requires escaping DEL.
    return json.dumps(value, ensure_ascii=False).replace("\x7f", r"\u007f")


def format_toml(name: str, exercises: Iterable[Exercise]) -> str:
    lines = [f"name = {_toml_string(name)}"]
    for exercise in exercises:
        lines.extend(("", "[[exercises]]", f"name = {_toml_string(exercise.name)}", f"sets = {exercise.count}"))
        lines.append(f"garmin = {_toml_string(format_code(exercise.code) if exercise.code else '-')}")
        if exercise.rest_seconds is not None:
            lines.append(f"rest_seconds = {exercise.rest_seconds}")
        if measurements := exercise.measurements:
            for field, key, cleared in (("reps", "repetitionCount", None), ("weight_kg", "weight", -1)):
                if not any(key in row for row in measurements):
                    continue
                values = (
                    '"."'
                    if key not in row
                    else '"-"'
                    if row[key] == cleared
                    else str(cast(int, row[key]) / 1000 if key == "weight" else row[key])
                    for row in measurements
                )
                lines.append(f"{field} = [{', '.join(values)}]")
    return "\n".join(lines) + "\n"


def format_text(name: str, exercises: Sequence[Exercise]) -> str:
    if len(name.splitlines()) != 1:
        raise InputError("The program name must be a single line for TXT output.")
    if any(exercise.measurements is not None for exercise in exercises):
        raise InputError("TXT cannot store per-set reps or weight. Remove those fields in a copy before converting.")
    if any(exercise.rest_seconds is not None for exercise in exercises):
        raise InputError("TXT cannot store rest_seconds. Remove that field in a copy before converting.")
    return f"# {name}\n" + "".join(
        f"{exercise.name} — {exercise.count} [garmin={format_code(exercise.code) if exercise.code else '-'}]\n"
        for exercise in exercises
    )
