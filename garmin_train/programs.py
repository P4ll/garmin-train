import re
from dataclasses import dataclass

from garmin_train.activity import NOTE_END, NOTE_START
from garmin_train.catalog import normalize, parse_code
from garmin_train.i18n import tr
from garmin_train.repositories.files import exercise_catalog, read_toml

SET_COUNT = re.compile(
    r"(?:\s*[:—–|]\s*|\s+-\s+)(?P<bare>\d+)\s*$|"
    r"(?:\s*[:—–|]\s*|\s+-\s+|\s+)(?P<count>\d+)\s*"
    r"(?:[xх×]\s*\d|подход(?:а|ов)?\b|sets?\b).*$",
    re.IGNORECASE,
)
SET_INDEX = re.compile(r"^(?:(?P<group>\d+(?:\s*[,–—-]\s*\d+)+)[.):]?|(?P<single>\d+)[.):])\s+")


@dataclass(frozen=True)
class Exercise:
    name: str
    count: int | None
    code: tuple[str, str | None] | None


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
        line = re.sub(r"^[-*•]\s+", "", line)
        index = SET_INDEX.match(line)
        refs.append((index["group"] or index["single"]) if index else None)
        if index:
            has_group |= index["group"] is not None
            line = line[index.end():]
        match = SET_COUNT.search(line)
        count = int(match["bare"] or match["count"]) if match else None
        name = line[:match.start()].strip() if match else line
        key = normalize(name)
        if not key or NOTE_START in name or NOTE_END in name or name.startswith("#"):
            raise ValueError(tr("Line {number}: an exercise name is required.", number=number))
        if count == 0:
            raise ValueError(tr("Line {number}: the set count must be greater than zero.", number=number))
        parsed.append((name, key, count))

    numbered = None
    if has_group or (all(refs) and all(count is None for _, _, count in parsed)):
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

    wanted = {key for _, key, _ in parsed if key not in aliases}
    matches = {}
    if wanted:
        for code, row in exercise_catalog().items():
            for label in (row["name_ru"], row["garmin_en"], *row["aliases"].split("|")):
                key = normalize(label)
                if key in wanted:
                    matches.setdefault(key, set()).add(code)
    exercises = []
    for name, key, count in parsed:
        if key in aliases:
            code = parse_code(aliases[key], name)
        else:
            options = matches.get(key, ())
            code = parse_code(next(iter(options)), name) if len(options) == 1 else None
        exercises.append(Exercise(name, count, code))
    return title, exercises, numbered


def load_program(path):
    data = read_toml(path)
    name, entries = data.get("name"), data.get("exercises")
    if not isinstance(name, str) or not name.strip() or not isinstance(entries, list) or not entries:
        raise ValueError(tr("The program requires a name and at least one [[exercises]] block."))
    exercises = []
    for number, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            raise ValueError(tr("Exercise {number}: an [[exercises]] block is required.", number=number))
        label, count, raw = entry.get("name"), entry.get("sets"), entry.get("garmin")
        if (not isinstance(label, str) or not label.strip() or len(label.splitlines()) != 1
                or NOTE_START in label or NOTE_END in label):
            raise ValueError(tr("Exercise {number}: name must be a non-empty single line.", number=number))
        if type(count) is not int or count < 1:
            raise ValueError(tr("Exercise {number}: sets must be a positive integer.", number=number))
        code = parse_code(raw, tr("Exercise {number}", number=number)) if raw is not None else None
        exercises.append(Exercise(label.strip(), count, code))
    return name.strip(), exercises
