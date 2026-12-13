from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from math import isfinite

from garmin_train.domain.catalog import format_code, normalize, parse_code
from garmin_train.i18n import tr


@dataclass(frozen=True)
class ExerciseSession:
    day: date
    measurements: tuple[tuple[int | None, float | None], ...]


@dataclass(frozen=True)
class DayProgress:
    day: date
    best: tuple[float, int] | None
    volume_kg: float | None
    partial_volume: bool


def _catalog_names(row):
    return row["name_ru"], row["garmin_en"], row["garmin_ru"], *row["aliases"].split("|")


def resolve_exercise(name, catalog, read_aliases):
    """Resolve only exact catalog names, codes, and aliases; never group fuzzy results."""
    query = normalize(name)
    if not query:
        raise ValueError(tr("Enter an exercise name or Garmin code."))
    if (code := name.strip().upper()) in catalog:
        return parse_code(code, name, catalog)
    if (code := read_aliases().get(query)) is not None:
        return parse_code(code, name, catalog)
    matches = [
        code for code, row in catalog.items() if any(query == normalize(label) for label in _catalog_names(row))
    ]
    if len(matches) > 1:
        raise ValueError(
            tr("Exercise name is ambiguous. Use a Garmin code: {codes}.", codes=", ".join(sorted(matches)))
        )
    return parse_code(matches[0], name, catalog) if matches else None


def exercise_sessions(workouts, name, *, catalog, start, end, code=None):
    """Collect comparable sessions from workout records; labels are reported by Garmin or the user."""
    query = normalize(name)
    target = format_code(code) if code else None
    specific = code is not None and code[1] is not None
    by_code = target is not None and name.strip().upper() == target
    known_names = (
        {normalize(value) for value in _catalog_names(catalog[target])} if target in catalog else set()
    )
    category_names = {}
    sessions = []
    codes = set()
    for log in workouts:
        day = date.fromisoformat(log["date"])
        if not start <= day <= end:
            continue
        measurements = []
        keys = log.get("label_keys")
        note_only = log.get("note_only")
        for index, (number, label, reps, weight, _) in enumerate(log["sets"]):
            key = keys[index] if keys else None
            label_name = normalize(label)
            if note_only and number in note_only:
                recorded_code = None
            elif key:
                recorded_code = format_code(key[2:])
            else:
                recorded_code = label if label in catalog else None
            code_matches = target is not None and recorded_code == target
            if code_matches and note_only is None and label != target:
                # An older journal may have a corrected label but only the original Garmin code.
                code_matches = label_name in known_names
            if by_code:
                if not code_matches:
                    continue
                if not specific:
                    category_names.setdefault(label_name, label)
            elif not (specific and code_matches) and (
                label_name != query or (target and recorded_code and recorded_code != target)
            ):
                continue
            if recorded_code:
                codes.add(recorded_code)
            reps = reps if type(reps) is int and reps > 0 else None
            weight = weight if type(weight) in (int, float) and isfinite(weight) and weight >= 0 else None
            measurements.append((reps, weight))
        if measurements:
            sessions.append((day, log["activity_id"], tuple(measurements)))
    if len(category_names) > 1:
        raise ValueError(
            tr(
                "Garmin code covers several recorded names. Use one of these names: {names}.",
                names=", ".join(sorted(category_names.values())),
            )
        )
    if len(codes) > 1:
        raise ValueError(
            tr("Exercise name is ambiguous. Use a Garmin code: {codes}.", codes=", ".join(sorted(codes)))
        )
    sessions.sort()
    return [ExerciseSession(day, measurements) for day, _, measurements in sessions]


def exercise_progress(sessions):
    by_day = defaultdict(list)
    for session in sessions:
        by_day[session.day].extend(session.measurements)
    result = []
    for day, measurements in sorted(by_day.items()):
        known = [(weight, reps) for reps, weight in measurements if weight is not None and reps is not None]
        best = max(known, default=None)
        volume = sum(weight * reps for weight, reps in known) if known else None
        result.append(DayProgress(day, best, volume, partial_volume=len(known) != len(measurements)))
    return result
