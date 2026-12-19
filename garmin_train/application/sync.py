from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import cast

from garmin_train.application.ports import ActivityHistory, WorkoutStore
from garmin_train.domain.activity import (
    ExerciseSet,
    SetLabelKey,
    kg,
    note_set_names,
    number_or_none,
    recorded_name,
    set_label_key,
)
from garmin_train.domain.catalog import format_code
from garmin_train.domain.constants.activity import ACTIVE_SET, REST_SET, STRENGTH
from garmin_train.domain.workout import StoredLabelKey, WorkoutLog, WorkoutSet
from garmin_train.i18n import tr


@dataclass
class SyncReport:
    total: int = 0
    with_sets: int = 0
    no_sets: int = 0
    failures: dict[int, str] = field(default_factory=dict)
    search_error: str | None = None


def _activity_id(item: object) -> int:
    value = cast("Mapping[str, object]", item).get("activityId") if isinstance(item, dict) else None
    if type(value) is not int or value < 1:
        raise ValueError(tr("Invalid Garmin activity ID."))
    return value


def _metadata(item: Mapping[str, object], activity_id: int, start: date, end: date) -> tuple[date, str] | None:
    kind = item.get("activityType")
    type_key = cast("Mapping[str, object]", kind).get("typeKey") if isinstance(kind, dict) else None
    if not isinstance(type_key, str):
        raise ValueError(tr("Invalid Garmin activity type."))
    if type_key != STRENGTH:
        return None
    started = item.get("startTimeLocal")
    if not isinstance(started, str) or len(started) < 11:
        raise ValueError(tr("Garmin did not return the workout's local start time."))
    day = datetime.fromisoformat(started).date()
    if not start <= day <= end:
        return None
    title = item.get("activityName")
    if title is not None and not isinstance(title, str):
        raise ValueError(tr("Invalid Garmin activity name."))
    return day, title or str(activity_id)


def _invalid_sets() -> ValueError:
    return ValueError(tr("Invalid Garmin exercise sets."))


def _active_sets(payload: object, activity_id: int) -> Iterator[tuple[ExerciseSet, SetLabelKey | None]]:
    fields = cast("Mapping[str, object]", payload)
    rows = fields.get("exerciseSets") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or ("activityId" in fields and _activity_id(payload) != activity_id):
        raise _invalid_sets()
    seen = set()
    for item in cast("list[object]", rows):
        row = cast("Mapping[str, object]", item)
        if not isinstance(item, dict) or row.get("setType") not in (ACTIVE_SET, REST_SET):
            raise _invalid_sets()
        if (
            not all(number_or_none(row.get(key)) for key in ("repetitionCount", "weight", "duration"))
            or (row.get("messageIndex") is not None and type(row["messageIndex"]) is not int)
            or (row.get("startTime") is not None and not isinstance(row["startTime"], str))
        ):
            raise _invalid_sets()
        exercises = row.get("exercises")
        if exercises is not None and (
            not isinstance(exercises, list)
            or any(
                not isinstance(ex, dict)
                or any(ex.get(key) is not None and not isinstance(ex[key], str) for key in ("category", "name"))
                or not number_or_none(ex.get("probability"))
                for ex in cast("list[Mapping[str, object]]", exercises)
            )
        ):
            raise _invalid_sets()
        recorded = cast("ExerciseSet", row)
        key = set_label_key(recorded)
        if row["setType"] == REST_SET:
            continue
        if key is not None:
            if key in seen:
                raise _invalid_sets()
            seen.add(key)
        yield recorded, key


def _failure(exc: Exception, message: str) -> str:
    # Garmin exceptions can contain signed URLs, response bodies, or credentials.
    return f"{type(exc).__name__}: {tr(message)}"


def _merge_workout_log(
    repository: ActivityHistory,
    activity_id: int,
    metadata: tuple[date, str],
    payload: object,
    prior: WorkoutLog | None,
) -> WorkoutLog | None:
    day, title = metadata
    previous_sets: dict[tuple[int | str | None, ...] | None, WorkoutSet]
    if prior:
        old_note_only = prior.get("note_only")
        previous_sets = {
            tuple(key): row
            for key, row in zip(prior.get("label_keys", ()), prior.get("sets", ()))
            if key is not None
        }
    else:
        old_note_only = None
        previous_sets = {}
    sets: list[WorkoutSet] = []
    keys: list[StoredLabelKey | None] = []
    note_only: set[int] = set()
    for number, (row, key) in enumerate(_active_sets(payload, activity_id), 1):
        if previous := previous_sets.get(key):
            name = previous[1]
            if old_note_only and previous[0] in old_note_only:
                note_only.add(number)
        else:
            name = recorded_name(row) if key is None else format_code(key[2:])
        sets.append([number, name, row.get("repetitionCount"), kg(row.get("weight")), row.get("duration")])
        keys.append(list(key) if key is not None else None)

    # Garmin notes are the only label source for sets without a stable key.
    if sets and (not prior or old_note_only is not None and None in keys):
        note_names = note_set_names(repository.read_activity_description(activity_id))
        if note_names is None:
            return None
        for number_text, name in note_names.items():
            index = int(number_text) - 1
            if index < len(sets) and (not prior or keys[index] is None):
                sets[index][1] = name
                note_only.add(index + 1)

    from_garmin = prior is None or "program" not in prior or prior.get("program_from_garmin", False)
    log: WorkoutLog = {
        "date": day.isoformat(),
        "activity_id": activity_id,
        "program": title if from_garmin else cast("WorkoutLog", prior)["program"],
        "sets": sets,
        "label_keys": keys,
    }
    if from_garmin:
        log["program_from_garmin"] = True
    if old_note_only is not None or not prior:
        log["note_only"] = sorted(note_only)
    return log


def _record(
    journal: WorkoutStore, repository: ActivityHistory, activity_id: int, metadata: tuple[date, str], report: SyncReport
) -> bool:
    report.total += 1
    try:
        with journal.lock(activity_id):
            payload = repository.read_exercise_sets(activity_id)
            prior = journal.read(activity_id)
            log = _merge_workout_log(repository, activity_id, metadata, payload, prior)
            if log is None:
                report.failures[activity_id] = tr(
                    "The garmin-train note block was edited manually. Fix it in Garmin before saving."
                )
                return False
            if prior:
                prior.pop("revision", None)
            if log != prior:
                journal.save(activity_id, log)
    except repository.errors as exc:
        report.failures[activity_id] = _failure(exc, "Could not fetch Garmin exercise sets or notes.")
        return repository.is_rate_limit(exc)
    except (ArithmeticError, KeyError, OSError, TypeError, ValueError) as exc:
        report.failures[activity_id] = _failure(exc, "Could not record Garmin exercise sets.")
    else:
        if log["sets"]:
            report.with_sets += 1
        else:
            report.no_sets += 1
    return False


def sync(journal: WorkoutStore, repository: ActivityHistory, start: date, end: date) -> SyncReport:
    if end < start:
        raise ValueError(tr("The end date is before the start date."))
    # Garmin's search boundary is not the journal's inclusive local-day boundary.
    search_end = end + timedelta(days=1) if end < date.max else end
    report, seen, offset = SyncReport(), set(), 0
    while True:
        try:
            page = repository.strength_activity_page(start, search_end, offset)
            if not isinstance(page, list):
                raise ValueError(tr("Invalid Garmin activity page."))
            ids = [_activity_id(item) for item in page]
        except repository.errors + (ValueError,) as exc:
            report.search_error = _failure(exc, "Could not search Garmin activities.")
            return report
        if not ids:
            return report
        offset += len(ids)
        seen.update(ids)
        if len(seen) != offset:
            report.search_error = tr("Garmin returned duplicate activities while paging.")
            return report
        for item, activity_id in zip(page, ids, strict=True):
            try:
                metadata = _metadata(cast("Mapping[str, object]", item), activity_id, start, end)
            except ValueError as exc:
                report.total += 1
                report.failures[activity_id] = _failure(exc, "Invalid Garmin activity metadata.")
                continue
            if metadata is not None and _record(journal, repository, activity_id, metadata, report):
                return report
