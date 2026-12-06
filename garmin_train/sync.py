from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from math import isfinite

from garminconnect import GarminConnectTooManyRequestsError

from garmin_train.activity import kg, note_set_names, recorded_name, set_label_key
from garmin_train.catalog import format_code
from garmin_train.i18n import tr
from garmin_train.repositories import files
from garmin_train.repositories.garmin import GARMIN_ERRORS, STRENGTH


@dataclass
class SyncReport:
    total: int = 0
    with_sets: int = 0
    no_sets: int = 0
    failures: dict[int, str] = field(default_factory=dict)
    search_error: str | None = None


def _activity_id(item):
    value = item.get("activityId") if isinstance(item, dict) else None
    if type(value) is not int or value < 1:
        raise ValueError(tr("Invalid Garmin activity ID."))
    return value


def _metadata(item, activity_id, start, end):
    kind = item.get("activityType")
    if not isinstance(kind, dict) or not isinstance(kind.get("typeKey"), str):
        raise ValueError(tr("Invalid Garmin activity type."))
    if kind["typeKey"] != STRENGTH:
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


def _number_or_none(value):
    return value is None or type(value) is int or (type(value) is float and isfinite(value))


def _invalid_sets():
    return ValueError(tr("Invalid Garmin exercise sets."))


def _active_sets(payload, activity_id):
    rows = payload.get("exerciseSets") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or ("activityId" in payload and _activity_id(payload) != activity_id):
        raise _invalid_sets()
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("setType") not in ("ACTIVE", "REST"):
            raise _invalid_sets()
        if (not all(_number_or_none(row.get(key)) for key in ("repetitionCount", "weight", "duration"))
                or (row.get("messageIndex") is not None and type(row["messageIndex"]) is not int)
                or (row.get("startTime") is not None and not isinstance(row["startTime"], str))):
            raise _invalid_sets()
        exercises = row.get("exercises")
        if exercises is not None and (not isinstance(exercises, list) or any(
            not isinstance(ex, dict)
            or any(ex.get(key) is not None and not isinstance(ex[key], str) for key in ("category", "name"))
            or not _number_or_none(ex.get("probability"))
            for ex in exercises
        )):
            raise _invalid_sets()
        key = set_label_key(row)
        if row["setType"] == "REST":
            continue
        if key is not None:
            if key in seen:
                raise _invalid_sets()
            seen.add(key)
        yield row, key


def _failure(exc, message):
    # Garmin exceptions can contain signed URLs, response bodies, or credentials.
    return f"{type(exc).__name__}: {tr(message)}"


def _is_rate_limit(exc):
    return (isinstance(exc, GarminConnectTooManyRequestsError)
            or getattr(getattr(exc, "response", None), "status_code", None) == 429)


def _merge_workout_log(repository, activity_id, metadata, payload, prior):
    day, title = metadata
    old_note_only = prior.get("note_only")
    previous_sets = {tuple(key): row
                     for key, row in zip(prior.get("label_keys", ()), prior.get("sets", ())) if key is not None}
    sets, keys, note_only = [], [], set()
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
        for number, name in note_names.items():
            index = int(number) - 1
            if index < len(sets) and (not prior or keys[index] is None):
                sets[index][1] = name
                note_only.add(index + 1)

    from_garmin = "program" not in prior or prior.get("program_from_garmin", False)
    log = {"date": day.isoformat(), "activity_id": activity_id, "program": title if from_garmin else prior["program"],
           "sets": sets, "label_keys": keys}
    if from_garmin:
        log["program_from_garmin"] = True
    if old_note_only is not None or not prior:
        log["note_only"] = sorted(note_only)
    return log


def _record(root, repository, activity_id, metadata, report):
    report.total += 1
    try:
        with files.lock_workout(root, activity_id):
            payload = repository.read_exercise_sets(activity_id)
            prior = files.read_workout(root, activity_id) or {}
            log = _merge_workout_log(repository, activity_id, metadata, payload, prior)
            if log is None:
                report.failures[activity_id] = tr("The garmin-train note block was edited manually. "
                                                  "Fix it in Garmin before saving.")
                return False
            if log != {key: value for key, value in prior.items() if key != "revision"}:
                files.save_workout(root, activity_id, log)
    except GARMIN_ERRORS as exc:
        report.failures[activity_id] = _failure(exc, "Could not fetch Garmin exercise sets or notes.")
        return _is_rate_limit(exc)
    except (ArithmeticError, KeyError, OSError, TypeError, ValueError) as exc:
        report.failures[activity_id] = _failure(exc, "Could not record Garmin exercise sets.")
    else:
        if log["sets"]:
            report.with_sets += 1
        else:
            report.no_sets += 1
    return False


def sync(root, repository, start: date, end: date) -> SyncReport:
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
        except (*GARMIN_ERRORS, ValueError) as exc:
            report.search_error = _failure(exc, "Could not search Garmin activities.")
            return report
        if not ids:
            return report
        unique = set(ids)
        if len(unique) != len(ids) or seen & unique:
            report.search_error = tr("Garmin returned duplicate activities while paging.")
            return report
        seen.update(unique)
        for item, activity_id in zip(page, ids, strict=True):
            try:
                metadata = _metadata(item, activity_id, start, end)
            except ValueError as exc:
                report.total += 1
                report.failures[activity_id] = _failure(exc, "Invalid Garmin activity metadata.")
                continue
            if metadata is not None and _record(root, repository, activity_id, metadata, report):
                return report
        offset += len(ids)
