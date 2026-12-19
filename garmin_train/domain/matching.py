from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from garmin_train.domain.catalog import Catalog, catalog_names, format_code, normalize
from garmin_train.domain.programs import Exercise, is_warmup
from garmin_train.domain.workout import WorkoutLog


@dataclass(frozen=True)
class Alignment:
    assignments: tuple[int | None, ...]
    score: float
    reordered: bool
    suggestions: dict[int, int]


def _exercise_indexes(
    exercises: Sequence[Exercise], catalog: Catalog
) -> tuple[dict[str, set[int]], dict[str, set[int]]]:
    codes: defaultdict[str, set[int]] = defaultdict(set)
    names: defaultdict[str, set[int]] = defaultdict(set)
    for i, exercise in enumerate(exercises):
        names[normalize(exercise.name)].add(i)
        if not exercise.code:
            continue
        planned_code = format_code(exercise.code)
        codes[planned_code].add(i)
        entry = catalog.get(planned_code)
        if entry and exercise.code[1]:
            for label in catalog_names(entry):
                names[normalize(label)].add(i)
    return codes, names


def _assign_sets(log: WorkoutLog, exercises: Sequence[Exercise], catalog: Catalog) -> tuple[int | None, ...]:
    codes, names = _exercise_indexes(exercises, catalog)
    keys = log.get("label_keys")
    notes = set(log.get("note_only", ()))
    assigned: list[int | None] = []
    no_matches: set[int] = set()
    for position, (number, raw, *_) in enumerate(log["sets"]):
        label = cast(str, raw or "")
        named = no_matches
        if label and label.upper() != "UNKNOWN":
            named = names.get(normalize(label), no_matches)
        key = keys[position] if keys else None
        code = None
        if number not in notes:
            if key and ("note_only" in log or not label or label in catalog):
                code = format_code(cast(Sequence[str | None], key[2:]))
            elif label in catalog:
                code = label
        if code and code != "UNKNOWN":
            specific = codes.get(code, no_matches)
            if "/" in code and specific:
                named = specific if len(specific) == 1 else named & specific
            else:
                named = {i for i in named if not exercises[i].code or i in specific}
        assigned.append(next(iter(named)) if len(named) == 1 else None)
    return tuple(assigned)


def align(log: WorkoutLog, exercises: Sequence[Exercise], catalog: Catalog) -> Alignment:
    """Only identities count as performed; position may suggest a correction, never prove one."""
    assigned = _assign_sets(log, exercises, catalog)
    counts = Counter(i for i in assigned if i is not None)
    reordered = list(counts) != sorted(counts)
    expected = [ex.count or 0 for ex in exercises]
    total = sum(expected)
    matched = sum(min(counts[i], count) for i, count in enumerate(expected))
    evidence = any(not is_warmup(exercises[i]) for i in counts)
    # Dice overlap caps excess sets and penalizes both omissions and unrelated additions.
    score = 2 * matched / (total + len(assigned)) if evidence else 0.0
    if reordered:
        score *= 0.9

    unassigned = assigned.count(None)
    if not unassigned:
        return Alignment(assigned, score, reordered, {})

    suggestions = {}
    missing = [i for i, count in enumerate(expected) if counts[i] < count]
    if len(missing) == 1 and unassigned == total - matched:
        suggestions = {pos: missing[0] for pos, value in enumerate(assigned) if value is None}
    elif not reordered and total == len(assigned):
        positions = [i for i, count in enumerate(expected) for _ in range(count)]
        if all(value is None or value == positions[pos] for pos, value in enumerate(assigned)):
            suggestions = {pos: positions[pos] for pos, value in enumerate(assigned) if value is None}
    return Alignment(assigned, score, reordered, suggestions)


def choose(log: WorkoutLog, candidates: Mapping[str, Sequence[Exercise]], catalog: Catalog) -> str | None:
    scores = sorted((align(log, exercises, catalog).score, key) for key, exercises in candidates.items())
    if not scores or scores[-1][0] < 0.55:
        return None
    if len(scores) > 1 and scores[-1][0] - scores[-2][0] < 0.05:
        return None
    return scores[-1][1]
