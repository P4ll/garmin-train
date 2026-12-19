from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from math import isfinite
from typing import cast

from garmin_train.domain.catalog import (
    Catalog,
    ExerciseCode,
    catalog_names,
    format_code,
    normalize,
    parse_code,
)
from garmin_train.domain.workout import StoredLabelKey, WorkoutLog
from garmin_train.i18n import tr


@dataclass(frozen=True)
class ExerciseSession:
    day: date
    measurements: tuple[tuple[int | None, float | None], ...]
    min_rir: float | None = None


@dataclass(frozen=True)
class DayProgress:
    day: date
    best: tuple[float, int] | None
    volume_kg: float | None
    partial_volume: bool


def resolve_exercise(
    name: str, catalog: Catalog, read_aliases: Callable[[], Mapping[str, str]]
) -> ExerciseCode | None:
    """Resolve only exact catalog names, codes, and aliases; never group fuzzy results."""
    query = normalize(name)
    if not query:
        raise ValueError(tr("Enter an exercise name or Garmin code."))
    if (code := name.strip().upper()) in catalog:
        return parse_code(code, name, catalog)
    if (alias_code := read_aliases().get(query)) is not None:
        return parse_code(alias_code, name, catalog)
    matches = [
        code for code, row in catalog.items() if any(query == normalize(label) for label in catalog_names(row))
    ]
    if len(matches) > 1:
        raise ValueError(
            tr("Exercise name is ambiguous. Use a Garmin code: {codes}.", codes=", ".join(sorted(matches)))
        )
    return parse_code(matches[0], name, catalog) if matches else None


def exercise_sessions(
    workouts: Iterable[WorkoutLog],
    name: str,
    *,
    catalog: Catalog,
    start: date,
    end: date,
    code: ExerciseCode | None = None,
    efforts: Mapping[tuple[int, int], float] | None = None,
) -> list[ExerciseSession]:
    """Collect comparable sessions from workout records; labels are reported by Garmin or the user."""
    collector = _SessionCollector(name, code, catalog)
    sessions = []
    for log in workouts:
        day = date.fromisoformat(log["date"])
        if not start <= day <= end:
            continue
        session = collector.collect(log, day, efforts)
        if session:
            sessions.append((day, log["activity_id"], session))
    collector.check_ambiguity()
    sessions.sort(key=lambda item: (item[0], item[1]))
    return [session for _, _, session in sessions]


class _SessionCollector:
    def __init__(self, name: str, code: ExerciseCode | None, catalog: Catalog) -> None:
        self.catalog = catalog
        self.query = normalize(name)
        self.target = format_code(code) if code else None
        self.specific = code is not None and code[1] is not None
        self.by_code = name.strip().upper() == self.target
        entry = catalog.get(self.target) if self.target is not None else None
        self.known_names = {normalize(value) for value in catalog_names(entry)} if entry is not None else set()
        self.category_names: dict[str, str] = {}
        self.codes: set[str] = set()

    def collect(
        self, log: WorkoutLog, day: date, efforts: Mapping[tuple[int, int], float] | None
    ) -> ExerciseSession | None:
        measurements = []
        min_rir = None
        keys = log.get("label_keys")
        note_only = log.get("note_only")
        for index, (raw_number, raw_label, reps, weight, _) in enumerate(log["sets"]):
            key = keys[index] if keys else None
            number = cast(int, raw_number)
            label = cast(str, raw_label or "")
            if not self._matches(label, key, number, note_only):
                continue
            reps = reps if type(reps) is int and reps > 0 else None
            weight = (
                weight
                if (type(weight) is int or type(weight) is float) and isfinite(weight) and weight >= 0
                else None
            )
            measurements.append((reps, weight))
            if efforts:
                rir = efforts.get((log["activity_id"], number))
                if rir is not None and (min_rir is None or rir < min_rir):
                    min_rir = rir
        return ExerciseSession(day, tuple(measurements), min_rir) if measurements else None

    def _matches(
        self, label: str, key: StoredLabelKey | None, number: int, note_only: list[int] | None
    ) -> bool:
        label_name = normalize(label)
        if note_only and number in note_only:
            recorded_code = None
        elif key:
            recorded_code = format_code(cast("Sequence[str | None]", key[2:]))
        else:
            recorded_code = label if label in self.catalog else None

        if self.target and recorded_code and recorded_code != self.target:
            return False
        code_matches = self.target is not None and recorded_code == self.target
        if code_matches and note_only is None and label != self.target:
            # An older journal may have a corrected label but only the original Garmin code.
            code_matches = label_name in self.known_names
        if self.by_code:
            if not code_matches:
                return False
            if not self.specific:
                self.category_names.setdefault(label_name, label)
        elif label_name != self.query and not (self.specific and code_matches):
            return False
        if recorded_code:
            self.codes.add(recorded_code)
        return True

    def check_ambiguity(self) -> None:
        if len(self.category_names) > 1:
            raise ValueError(
                tr(
                    "Garmin code covers several recorded names. Use one of these names: {names}.",
                    names=", ".join(sorted(self.category_names.values())),
                )
            )
        if len(self.codes) > 1:
            raise ValueError(
                tr(
                    "Exercise name is ambiguous. Use a Garmin code: {codes}.",
                    codes=", ".join(sorted(self.codes)),
                )
            )


def exercise_progress(sessions: Iterable[ExerciseSession]) -> list[DayProgress]:
    by_day: defaultdict[date, list[tuple[int | None, float | None]]] = defaultdict(list)
    for session in sessions:
        by_day[session.day].extend(session.measurements)
    result = []
    for day, measurements in sorted(by_day.items()):
        known = [(weight, reps) for reps, weight in measurements if weight is not None and reps is not None]
        best = max(known, default=None)
        volume = sum(weight * reps for weight, reps in known) if known else None
        result.append(DayProgress(day, best, volume, partial_volume=len(known) != len(measurements)))
    return result
