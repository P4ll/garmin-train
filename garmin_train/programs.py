import json
import re
from dataclasses import dataclass, replace
from pathlib import Path

from garmin_train.activity import NOTE_END, NOTE_START, parse_measurements
from garmin_train.catalog import format_code, normalize, parse_code
from garmin_train.i18n import tr
from garmin_train.repositories import files

SET_COUNT = re.compile(
    r"(?:\s*[:—–|]\s*|\s+-\s+)(?P<bare>\d+)\s*$|"
    r"(?:\s*[:—–|]\s*|\s+-\s+|\s+)(?P<count>\d+)\s*"
    r"(?:[xх×]\s*\d|подход(?:а|ов)?\b|sets?\b).*$",
    re.IGNORECASE,
)
SET_INDEX = re.compile(r"^(?:(?P<group>\d+(?:\s*[,–—-]\s*\d+)+)[.):]?|(?P<single>\d+)[.):])\s+")
TAGGED_SET = re.compile(r"(.+) — (\d+) \[garmin=(.*)\]")


@dataclass(frozen=True)
class Exercise:
    name: str
    count: int | None
    code: tuple[str, str | None] | None
    measurements: tuple[dict[str, int | None], ...] | None = None


def _matching_codes(keys, aliases):
    codes = {key: parse_code(aliases[key], key) for key in keys & aliases.keys()}
    wanted = keys - codes.keys()
    if not wanted:
        return codes
    matches = {}
    for code, row in files.exercise_catalog().items():
        for label in (row["name_ru"], row["garmin_en"], *row["aliases"].split("|")):
            key = normalize(label)
            if key in wanted:
                matches.setdefault(key, set()).add(code)
    codes.update((key, parse_code(next(iter(options)), key)) for key, options in matches.items() if len(options) == 1)
    return codes


def parse_text_program(text, title, aliases):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if lines and re.match(r"^#+\s", lines[0]):
        title = lines.pop(0).lstrip("#").strip()
    if not lines:
        raise ValueError(tr("The program is empty. Enter one exercise per line."))

    parsed = []
    refs = []
    has_group = False
    for number, line in enumerate(lines, 1):
        if tagged := TAGGED_SET.fullmatch(line):
            name, count, raw = tagged.groups()
            count, key = int(count), None
            code = None if raw == "-" else parse_code(raw, tr("Exercise {number}", number=number))
            refs.append(None)
        else:
            line = re.sub(r"^[-*•]\s+", "", line)
            index = SET_INDEX.match(line)
            refs.append((index["group"] or index["single"]) if index else None)
            if index:
                has_group |= index["group"] is not None
                line = line[index.end():]
            match = SET_COUNT.search(line)
            count = int(match["bare"] or match["count"]) if match else None
            if not index and not match and re.match(r"^\d+\s", line):
                raise ValueError(tr("Line {number}: write a single set number as '1.' or add a set count.",
                                    number=number))
            name = line[:match.start()].strip() if match else line
            key, code = normalize(name), None
        if NOTE_START in name or NOTE_END in name or (key is not None and (not key or name.startswith("#"))):
            raise ValueError(tr("Line {number}: an exercise name is required.", number=number))
        if count == 0:
            raise ValueError(tr("Line {number}: the set count must be greater than zero.", number=number))
        parsed.append((name, key, count, code))

    numbered = None
    if has_group or any(ref and count is None for ref, (_, _, count, _) in zip(refs, parsed, strict=True)):
        if any(count is not None for _, _, count, _ in parsed):
            raise ValueError(tr("Do not mix recorded set numbers with set counts in a TXT program."))
        if not all(refs):
            raise ValueError(tr("Specify set numbers on every line of a numbered program."))
        numbered = []
        for ref in refs:
            ranges = []
            for token in ref.split(","):
                bounds = re.split(r"[-–—]", token)
                first, last = int(bounds[0]), int(bounds[-1])
                if len(bounds) > 2 or not 1 <= first <= last:
                    raise ValueError(tr("Invalid set number or range: {token}.", token=token.strip()))
                ranges.append((first, last))
            numbered.append(ranges)

    codes = _matching_codes({key for _, key, _, _ in parsed if key is not None}, aliases)
    exercises = [Exercise(name, count, code or codes.get(key)) for name, key, count, code in parsed]
    return title, exercises, numbered


def require_set_counts(exercises):
    if any(exercise.count is None or exercise.count < 1 for exercise in exercises):
        raise ValueError(tr("The coach needs a program with fixed set counts."))


def _planned_measurements(entry, count, exercise):
    reps, weights = entry.get("reps"), entry.get("weight_kg")
    if reps is None and weights is None:
        return None
    for field, values in (("reps", reps), ("weight_kg", weights)):
        if values is not None and (not isinstance(values, list) or len(values) != count):
            raise ValueError(tr("{exercise}: {field} must contain one value per set.", exercise=exercise, field=field))
    changes = []
    for index in range(count):
        rep, weight = reps[index] if reps is not None else ".", weights[index] if weights is not None else "."
        try:
            if type(rep) is not int and rep not in (".", "-"):
                raise ValueError(tr("Reps must be an integer."))
            if type(weight) not in (int, float) and weight not in (".", "-"):
                raise ValueError(tr("Weight must be a number in kg."))
            changes.append(parse_measurements((str(rep), str(weight))))
        except (ValueError, ArithmeticError) as exc:
            raise ValueError(tr("{exercise}, set {number}: {error}",
                                exercise=exercise, number=index + 1, error=exc)) from exc
    return tuple(changes) if any(changes) else None


def load_program(path, root):
    data = files.read_toml(path)
    name, entries = data.get("name"), data.get("exercises")
    if not isinstance(name, str) or not name.strip() or not isinstance(entries, list) or not entries:
        raise ValueError(tr("The program requires a name and at least one [[exercises]] block."))
    parsed = []
    for number, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            raise ValueError(tr("Exercise {number}: an [[exercises]] block is required.", number=number))
        unknown = entry.keys() - {"name", "sets", "garmin", "reps", "weight_kg"}
        if unknown:
            raise ValueError(tr("Exercise {number}: unknown TOML fields: {fields}.",
                                number=number, fields=", ".join(sorted(unknown))))
        label, count, raw = entry.get("name"), entry.get("sets"), entry.get("garmin")
        if label is not None and (not isinstance(label, str) or not label.strip() or len(label.splitlines()) != 1
                                  or NOTE_START in label or NOTE_END in label):
            raise ValueError(tr("Exercise {number}: name must be a non-empty single line.", number=number))
        if type(count) is not int or count < 1:
            raise ValueError(tr("Exercise {number}: sets must be a positive integer.", number=number))
        exercise = tr("Exercise {number}", number=number)
        code = parse_code(raw, exercise) if raw not in (None, "-") else None
        if label is None:
            if code is None:
                raise ValueError(tr("{exercise}: specify name or a Garmin code.", exercise=exercise))
            identifier = format_code(code)
            label = files.exercise_catalog()[identifier]["garmin_en"] or identifier
        label = label.strip()
        key = (normalize(label) or None) if raw is None else None
        parsed.append((label, count, code, key, _planned_measurements(entry, count, exercise)))
    keys = {key for _, _, _, key, _ in parsed if key is not None}
    codes = _matching_codes(keys, files.read_aliases(root)) if keys else {}
    return name.strip(), [Exercise(label, count, code or codes.get(key), changes)
                         for label, count, code, key, changes in parsed]


def read_program_source(root, reference):
    path = Path(reference)
    match path.suffix.lower():
        case ".txt":
            return files.read_text_program(path)
        case ".toml":
            return load_program(path, root)
        case _:
            return files.read_saved_program(reference)


def program_name(reference):
    path = Path(reference)
    return path.stem if path.suffix.lower() in (".txt", ".toml") else reference


def load_counted_program(root, reference):
    source = read_program_source(root, reference)
    if not isinstance(source, str):
        return source
    name, exercises, numbered = parse_text_program(source, program_name(reference), files.read_aliases(root))
    if numbered is not None:
        raise ValueError(tr("The coach needs a program with set counts, not recorded set numbers."))
    require_set_counts(exercises)
    return name, exercises


def _ordered_exercises(exercises, numbered):
    if numbered is None:
        for exercise in exercises:
            if exercise.count is None:
                raise ValueError(tr("Add a set count for {exercise!r} before converting to TOML.",
                                    exercise=exercise.name))
        return exercises

    ordered = []
    next_set, previous = 1, None
    for first, last, index in sorted((first, last, index) for index, ranges in enumerate(numbered)
                                     for first, last in ranges):
        if first != next_set:
            raise ValueError(tr("To convert to TOML, set numbers must cover 1 through the last set exactly once."))
        count = last - first + 1
        if index == previous:
            ordered[-1] = replace(ordered[-1], count=ordered[-1].count + count)
        else:
            ordered.append(replace(exercises[index], count=count))
        next_set, previous = last + 1, index
    return ordered


def _toml_string(value):
    # TOML also requires escaping DEL.
    return json.dumps(value, ensure_ascii=False).replace("\x7f", r"\u007f")


def _format_toml(name, exercises):
    lines = [f"name = {_toml_string(name)}"]
    for exercise in exercises:
        lines.extend(("", "[[exercises]]", f"name = {_toml_string(exercise.name)}", f"sets = {exercise.count}"))
        lines.append(f"garmin = {_toml_string(format_code(exercise.code) if exercise.code else '-')}")
    return "\n".join(lines) + "\n"


def _format_text(name, exercises):
    if len(name.splitlines()) != 1:
        raise ValueError(tr("The program name must be a single line for TXT output."))
    if any(exercise.measurements is not None for exercise in exercises):
        raise ValueError(tr("TXT cannot store per-set reps or weight. Remove those fields in a copy before converting."))
    return f"# {name}\n" + "".join(
        f"{exercise.name} — {exercise.count} [garmin={format_code(exercise.code) if exercise.code else '-'}]\n"
        for exercise in exercises
    )


def convert_program(root, source, destination):
    match source.suffix.lower(), destination.suffix.lower():
        case ".txt", ".toml":
            text = files.read_text_program(source)
            name, exercises, numbered = parse_text_program(text, source.stem, files.read_aliases(root))
            output = _format_toml(name, _ordered_exercises(exercises, numbered))
        case ".toml", ".txt":
            output = _format_text(*load_program(source, root))
        case _:
            raise ValueError(tr("Use a .txt source and .toml destination, or vice versa."))
    files.write_program(destination, output)
