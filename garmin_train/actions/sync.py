from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import cast

from garmin_train.actions.ports import ActivityHistory, WorkoutStore
from garmin_train.actions.workspace import Workspace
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
from garmin_train.errors import (
    ApplicationError,
    AuthenticationError,
    ConflictError,
    InputError,
    StorageError,
    UpstreamError,
)
from garmin_train.i18n import tr

AUTO_SYNC_INTERVAL_SECONDS = 15 * 60


@dataclass
class SyncReport:
    total: int = 0
    with_sets: int = 0
    no_sets: int = 0
    failures: dict[int, ApplicationError] = field(default_factory=dict)
    search_error: ApplicationError | None = None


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


def _validated_set(item: object) -> ExerciseSet:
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
    if exercises is not None:
        if not isinstance(exercises, list):
            raise _invalid_sets()
        for ex in cast("list[Mapping[str, object]]", exercises):
            if (
                not isinstance(ex, dict)
                or any(ex.get(key) is not None and not isinstance(ex[key], str) for key in ("category", "name"))
                or not number_or_none(ex.get("probability"))
            ):
                raise _invalid_sets()
    return cast("ExerciseSet", row)


def _active_sets(payload: object, activity_id: int) -> Iterator[tuple[ExerciseSet, SetLabelKey | None]]:
    fields = cast("Mapping[str, object]", payload)
    rows = fields.get("exerciseSets") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or ("activityId" in fields and _activity_id(payload) != activity_id):
        raise _invalid_sets()
    seen = set()
    for item in cast("list[object]", rows):
        recorded = _validated_set(item)
        key = set_label_key(recorded)
        if recorded["setType"] == REST_SET:
            continue
        if key is not None:
            if key in seen:
                raise _invalid_sets()
            seen.add(key)
        yield recorded, key


def _failure(kind: type[ApplicationError], exc: Exception, message: str) -> ApplicationError:
    # Garmin exceptions can contain signed URLs, response bodies, or credentials.
    return kind("{kind}: {reason}", kind=type(exc.__cause__ or exc).__name__, reason=tr(message))


def _merge_sets(
    rows: Iterator[tuple[ExerciseSet, SetLabelKey | None]], prior: WorkoutLog | None
) -> tuple[list[WorkoutSet], list[StoredLabelKey | None], set[int] | None]:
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
    for number, (row, key) in enumerate(rows, 1):
        if previous := previous_sets.get(key):
            name = previous[1]
            if old_note_only and previous[0] in old_note_only:
                note_only.add(number)
        else:
            name = recorded_name(row) if key is None else format_code(key[2:])
        sets.append([number, name, row.get("repetitionCount"), kg(row.get("weight")), row.get("duration")])
        keys.append(list(key) if key is not None else None)

    return sets, keys, note_only if old_note_only is not None or not prior else None


def _merge_workout_log(
    repository: ActivityHistory,
    activity_id: int,
    metadata: tuple[date, str],
    payload: object,
    prior: WorkoutLog | None,
) -> WorkoutLog | None:
    day, title = metadata
    sets, keys, note_only = _merge_sets(_active_sets(payload, activity_id), prior)
    # Garmin notes are the only label source for sets without a stable key.
    if sets and note_only is not None and (not prior or None in keys):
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
    if note_only is not None:
        log["note_only"] = sorted(note_only)
    return log


def _record(
    journal: WorkoutStore, repository: ActivityHistory, activity_id: int, metadata: tuple[date, str], report: SyncReport
) -> bool:
    report.total += 1
    request_errors: tuple[type[Exception], ...] = (UpstreamError, *repository.errors)
    try:
        with journal.lock(activity_id):
            payload = repository.read_exercise_sets(activity_id)
            prior = journal.read(activity_id)
            log = _merge_workout_log(repository, activity_id, metadata, payload, prior)
            if log is None:
                report.failures[activity_id] = ConflictError(
                    "The garmin-train note block was edited manually. Fix it in Garmin before saving."
                )
                return False
            if prior:
                prior.pop("revision", None)
            if log != prior:
                journal.save(activity_id, log)
    except AuthenticationError as exc:
        report.failures[activity_id] = exc
        return True
    except request_errors as exc:
        report.failures[activity_id] = _failure(UpstreamError, exc, "Could not fetch Garmin exercise sets or notes.")
        return repository.is_rate_limit(exc)
    except (ConflictError, StorageError) as exc:
        report.failures[activity_id] = exc
    except OSError as exc:
        report.failures[activity_id] = _failure(StorageError, exc, "Could not record Garmin exercise sets.")
    except (ArithmeticError, KeyError, TypeError, ValueError) as exc:
        report.failures[activity_id] = _failure(UpstreamError, exc, "Could not record Garmin exercise sets.")
    else:
        if log["sets"]:
            report.with_sets += 1
        else:
            report.no_sets += 1
    return False


def _search_activities(
    repository: ActivityHistory, start: date, end: date, report: SyncReport
) -> Iterator[tuple[object, int]]:
    # Garmin's search boundary is not the journal's inclusive local-day boundary.
    search_end = end + timedelta(days=1) if end < date.max else end
    seen: set[int] = set()
    offset = 0
    request_errors: tuple[type[Exception], ...] = (UpstreamError, ValueError, *repository.errors)
    while True:
        try:
            page = repository.strength_activity_page(start, search_end, offset)
            if not isinstance(page, list):
                raise ValueError(tr("Invalid Garmin activity page."))
            ids = [_activity_id(item) for item in page]
        except AuthenticationError as exc:
            report.search_error = exc
            return
        except request_errors as exc:
            report.search_error = _failure(UpstreamError, exc, "Could not search Garmin activities.")
            return
        if not ids:
            return
        offset += len(ids)
        seen.update(ids)
        if len(seen) != offset:
            report.search_error = UpstreamError("Garmin returned duplicate activities while paging.")
            return
        yield from zip(page, ids, strict=True)


def sync(journal: WorkoutStore, repository: ActivityHistory, start: date, end: date) -> SyncReport:
    if end < start:
        raise InputError("The end date is before the start date.")
    report = SyncReport()
    for item, activity_id in _search_activities(repository, start, end, report):
        try:
            metadata = _metadata(cast("Mapping[str, object]", item), activity_id, start, end)
        except ValueError as exc:
            report.total += 1
            report.failures[activity_id] = _failure(UpstreamError, exc, "Invalid Garmin activity metadata.")
            continue
        if metadata is not None and _record(journal, repository, activity_id, metadata, report):
            break
    return report


@dataclass(frozen=True)
class SyncResult:
    total: int = 0
    error: ApplicationError | None = None


def sync_with_status(
    workspace: Workspace, start: date, end: date, today: date, *, auto: bool, enabled: bool
) -> SyncResult | None:
    status = workspace.settings.sync_status()
    now = datetime.now().timestamp()
    if auto and (
        not enabled
        or not workspace.garmin.connected()
        or now - status.get("attempt", 0) < AUTO_SYNC_INTERVAL_SECONDS
    ):
        return None
    if end == today:
        status["attempt"] = now
    try:
        repository = workspace.garmin.connect()
    except (AuthenticationError, UpstreamError) as exc:
        result = SyncResult(error=exc)
    else:
        report = sync(workspace.journal, repository, start, end)
        if report.failures or report.search_error:
            errors = (*report.failures.values(), report.search_error)
            authentication = next((error for error in errors if isinstance(error, AuthenticationError)), None)
            if authentication:
                kind: type[ApplicationError] = AuthenticationError
                next_step = str(authentication)
            else:
                kind = next(
                    kind for kind in (UpstreamError, StorageError, ConflictError)
                    if any(isinstance(error, kind) for error in errors)
                )
                next_step = "Try again later."
            result = SyncResult(error=kind(
                "Sync incomplete: {updated} workouts updated, {failed} errors. {next_step}",
                updated=report.with_sets + report.no_sets,
                failed=len(report.failures) + bool(report.search_error),
                next_step=tr(next_step),
            ))
        else:
            result = SyncResult(total=report.total)
    if result.error is not None:
        status["error"] = str(result.error)
    else:
        status.pop("error", None)
        status["success"] = datetime.now().strftime("%d.%m.%Y в %H:%M")
        status["period"] = f"{start:%d.%m.%Y} — {end:%d.%m.%Y}"
    workspace.settings.save_sync_status(status)
    return result
