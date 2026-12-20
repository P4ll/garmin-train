from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Annotated, Literal, NotRequired, TypedDict, TypeGuard

from pydantic import AfterValidator, Field, FiniteFloat

from garmin_train.domain.catalog import ExerciseCode, format_code
from garmin_train.domain.constants.activity import (
    ACTIVE_SET,
    NOTE_END,
    NOTE_SET_LINE,
    NOTE_START,
)
from garmin_train.errors import InputError
from garmin_train.i18n import tr

if TYPE_CHECKING:
    from garmin_train.domain.programs import Exercise


type ActivityId = Annotated[int, Field(gt=0, lt=2**63)]
type _Number = int | FiniteFloat


def _start_time(value: str) -> str:
    if value:
        datetime.fromisoformat(value)
    return value  # Preserve Garmin's exact timestamp when writing an edit back.


class RecentActivity(TypedDict):
    activityId: ActivityId | Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]
    startTimeLocal: str
    activityName: str


class RecordedExercise(TypedDict, total=False):
    category: str | None
    name: str | None
    probability: _Number | None


class ExerciseSet(TypedDict):
    setType: Literal["ACTIVE", "REST"]
    repetitionCount: NotRequired[_Number | None]
    weight: NotRequired[_Number | None]
    duration: NotRequired[_Number | None]
    messageIndex: NotRequired[int | None]
    wktStepIndex: NotRequired[int | None]
    startTime: NotRequired[Annotated[str, AfterValidator(_start_time)] | None]
    exercises: NotRequired[list[RecordedExercise] | None]


class ExerciseSets(TypedDict):
    exerciseSets: list[ExerciseSet]
    activityId: NotRequired[ActivityId]


class ActivitySets(TypedDict):
    sets: ExerciseSets


class ActivityState(ActivitySets):
    description: str


type SetLabelKey = tuple[int | None, str | None, str | None, str | None]
type SetRanges = Sequence[Sequence[tuple[int, int]]]
type Measurements = dict[str, int | None]
type _RecordedCode = tuple[str | None, str | None]
type SnapshotRow = tuple[
    str,
    int | None,
    int | None,
    datetime | None,
    float | None,
    float | None,
    float | None,
    list[_RecordedCode],
    _RecordedCode,
]


def valid_activity_id(activity_id: object) -> TypeGuard[int]:
    return type(activity_id) is int and 0 < activity_id < 2**63


def exercise_code(exercise: RecordedExercise) -> _RecordedCode:
    category, name = exercise.get("category"), exercise.get("name")
    return category, None if name == category else name


def _recorded_code(row: ExerciseSet) -> _RecordedCode:
    exercises = row.get("exercises")
    if not exercises:
        return None, None
    return exercise_code(max(exercises, key=lambda e: e.get("probability") or 0))


def recorded_name(row: ExerciseSet) -> str:
    return format_code(_recorded_code(row))


def set_label_key(row: ExerciseSet) -> SetLabelKey | None:
    index, start = row.get("messageIndex"), row.get("startTime")
    if index is None and not start:
        return None
    return index, datetime.fromisoformat(start).isoformat() if start else None, *_recorded_code(row)


def kg(weight: float | None) -> float | None:
    return None if weight in (None, -1) else weight / 1000


def propose(
    before: ActivitySets, exercises: Sequence[Exercise], numbered: SetRanges | None = None
) -> dict[int, int | None]:
    active = [i for i, row in enumerate(before["sets"]["exerciseSets"]) if row["setType"] == ACTIVE_SET]
    if numbered is not None:
        assignments: dict[int, int | None] = dict.fromkeys(active)
        for choice, ranges in enumerate(numbered, 1):
            for first, last in ranges:
                if last > len(active):
                    raise InputError(
                        "Set {last} does not exist: Garmin recorded {count} sets.",
                        last=last,
                        count=len(active),
                    )
                for number in range(first, last + 1):
                    i = active[number - 1]
                    if assignments[i] is not None:
                        raise InputError("Set {number} is listed more than once.", number=number)
                    assignments[i] = choice
        return assignments
    missing = sum(ex.count is None for ex in exercises)
    remaining = len(active) - sum(ex.count or 0 for ex in exercises)
    if remaining < missing or (remaining > missing and missing != 1):
        # shortcut: do not guess where sets shifted without reliable exercise markers from the watch.
        return dict.fromkeys(active)
    inferred = remaining if missing == 1 else 1
    ordered = (i for i, ex in enumerate(exercises, 1) for _ in range(ex.count or inferred))
    return dict(zip(active, ordered, strict=True))


def planned_measurements(
    exercises: Sequence[Exercise], assignments: Mapping[int, int | None]
) -> tuple[dict[int, Measurements], list[tuple[int, int, int]]]:
    configured: dict[int, list[int]] = {
        number: [] for number, exercise in enumerate(exercises, 1) if exercise.measurements is not None
    }
    changes: dict[int, Measurements] = {}
    skipped: list[tuple[int, int, int]] = []
    if not configured:
        return changes, skipped
    for index, choice in assignments.items():
        if choice in configured:
            configured[choice].append(index)
    for number, indices in configured.items():
        measurements = exercises[number - 1].measurements
        assert measurements is not None
        if len(indices) == len(measurements):
            changes.update(zip(indices, measurements, strict=True))
        else:
            skipped.append((number, len(indices), len(measurements)))
    return changes, skipped


def parse_integer(value: str, error: str) -> int:
    try:
        return int(value)
    except ValueError as exc:
        raise InputError(error) from exc


def parse_measurements(fields: Sequence[str]) -> Measurements:
    updated = {}
    if fields and fields[0] != ".":
        reps = None if fields[0] == "-" else parse_integer(fields[0], "Reps must be an integer.")
        if reps is not None and reps < 0:
            raise InputError("Reps must be non-negative.")
        updated["repetitionCount"] = reps
    if len(fields) == 2 and fields[1] != ".":
        if fields[1] == "-":
            updated["weight"] = -1
        else:
            try:
                grams = Decimal(fields[1].replace(",", ".")) * 1000
            except InvalidOperation as exc:
                raise InputError("Weight must be a number in kg.") from exc
            if not grams.is_finite() or not 0 <= grams <= 10_000_000 or grams != grams.to_integral_value():
                raise InputError("Weight must be between 0 and 10000 kg, to the nearest gram.")
            updated["weight"] = int(grams)
    return updated


def _split_note(description: str) -> tuple[str, list[str]]:
    if NOTE_START not in description and NOTE_END not in description:
        return description, []
    first, sep, tail = description.partition(NOTE_START)
    if (
        not sep
        or (first and not first.endswith("\n\n"))
        or not tail.startswith("\n")
        or not tail.endswith(f"\n{NOTE_END}")
        or NOTE_START in tail
        or tail.count(NOTE_END) != 1
    ):
        raise InputError("The garmin-train note block was edited manually. Fix it in Garmin before saving.")
    return first.removesuffix("\n\n"), tail[1:].removesuffix(f"\n{NOTE_END}").split("\n")


def _join_note(description: str, lines: Sequence[str]) -> str:
    if not lines:
        return description
    return (f"{description}\n\n" if description else "") + "\n".join([NOTE_START, *lines, NOTE_END])


def with_note(description: str, lines: Sequence[str]) -> str:
    original, _ = _split_note(description)
    return _join_note(original, lines)


def note_set_names(description: str) -> dict[str, str] | None:
    try:
        _, lines = _split_note(description)
    except ValueError:
        # A measurement-only edit may leave a malformed note untouched.
        return None
    return {
        number: match[1]
        for line in lines
        if (match := NOTE_SET_LINE.fullmatch(line))
        for number in match[3].split(", ")
    }


def without_note_sets(description: str, numbers: Collection[int]) -> str:
    if not numbers:
        return description
    original, lines = _split_note(description)
    removed = {str(number) for number in numbers}
    kept = []
    for line in lines:
        match = NOTE_SET_LINE.fullmatch(line)
        if match is None:
            kept.append(line)
        elif remaining := [number for number in match[3].split(", ") if number not in removed]:
            kept.append(match[1] + match[2] + ", ".join(remaining))
    return _join_note(original, kept)


def assign_exercise(row: ExerciseSet, code: ExerciseCode) -> ExerciseSet:
    if [exercise_code(e) for e in row.get("exercises") or []] == [code]:
        return row
    category, name = code
    updated = row.copy()
    updated["exercises"] = [{"category": category, "name": name, "probability": 100.0}]
    return updated


def apply_program(
    before: ActivityState,
    rows: list[ExerciseSet],
    assignments: Mapping[int, int | None],
    exercises: Sequence[Exercise],
) -> tuple[ActivityState, list[str]]:
    sets = rows.copy()
    names = []
    notes: dict[str, list[str]] = {}
    for number, (i, choice) in enumerate(assignments.items(), 1):
        row = rows[i]
        if choice is None:
            raise InputError("Set {number}: choose an exercise or 0 to keep the Garmin label.", number=number)
        if not choice:
            names.append(recorded_name(row))
            continue
        ex = exercises[choice - 1]
        names.append(ex.name)
        if ex.code is None:
            notes.setdefault(ex.name, []).append(str(number))
        else:
            sets[i] = assign_exercise(row, ex.code)
    lines = [
        tr("{name} — sets {numbers}", name=name, numbers=", ".join(numbers)) for name, numbers in notes.items()
    ]
    updated = before["sets"].copy()
    updated["exerciseSets"] = sets
    return {"sets": updated, "description": with_note(before["description"], lines)}, names


def snapshot_values(state: ActivityState) -> list[SnapshotRow]:
    def comparable(row: ExerciseSet) -> SnapshotRow:
        start = row.get("startTime")
        return (
            row["setType"],
            row.get("messageIndex"),
            row.get("wktStepIndex"),
            datetime.fromisoformat(start) if start else None,
            row.get("duration"),
            row.get("repetitionCount"),
            kg(row.get("weight")),
            [exercise_code(e) for e in row.get("exercises") or []],
            _recorded_code(row),
        )

    return [comparable(row) for row in state["sets"]["exerciseSets"]]
