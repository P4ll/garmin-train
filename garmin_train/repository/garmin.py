from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Self, cast

from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectTooManyRequestsError,
)
from pydantic import BaseModel, TypeAdapter, ValidationError

from garmin_train.domain.activity import (
    ActivityId,
    ActivityState,
    ExerciseSets,
    RecentActivity,
)
from garmin_train.domain.constants.activity import ACTIVE_SET, STRENGTH
from garmin_train.errors import (
    AuthenticationError,
    InputError,
    StorageError,
    UpstreamError,
)
from garmin_train.repository.constants.garmin import (
    FITNESS_EQUIPMENT,
    GARMIN_ERRORS,
    TOKEN_FILE,
)


class _ActivityType(BaseModel):
    typeKey: str


class _ActivitySummary(BaseModel):
    startTimeLocal: str | None = None


class _GarminActivity(_ActivitySummary):
    activityTypeDTO: _ActivityType | None = None
    summaryDTO: _ActivitySummary | None = None
    activityName: str | None = None
    description: str | None = None


class _WorkoutCreated(BaseModel):
    workoutId: ActivityId


_RECENT = TypeAdapter(list[RecentActivity])
_SETS = TypeAdapter(ExerciseSets)


@contextmanager
def _request(auth_message: str = "The Garmin session expired. Sign in again.") -> Iterator[None]:
    try:
        yield
    except GarminConnectAuthenticationError as exc:
        raise AuthenticationError(auth_message) from exc
    except GARMIN_ERRORS as exc:
        raise UpstreamError("Could not connect to Garmin. Check your connection and try again.") from exc


_LOGIN_REJECTED = "Garmin rejected the sign-in. Check your email, password or code and try again."


class ExpiredSessionError(Exception):
    """Garmin rejected the cached session."""


class GarminRepository:
    errors = GARMIN_ERRORS

    @staticmethod
    def connected(root: Path) -> bool:
        return (root / TOKEN_FILE).is_file()

    @staticmethod
    def is_rate_limit(exc: Exception) -> bool:
        if isinstance(exc, UpstreamError) and isinstance(exc.__cause__, Exception):
            exc = exc.__cause__
        return (
            isinstance(exc, GarminConnectTooManyRequestsError)
            or getattr(getattr(exc, "response", None), "status_code", None) == 429
        )

    def __init__(self, api: Garmin) -> None:
        self._api = api

    @classmethod
    def resume(cls, root: Path) -> Self | None:
        cache = root / TOKEN_FILE
        if not cache.is_file():
            return None
        api = Garmin()
        try:
            api.login(str(cache))
        except GarminConnectAuthenticationError as exc:
            raise ExpiredSessionError from exc
        except GARMIN_ERRORS as exc:
            raise UpstreamError("Could not connect to Garmin. Check your connection and try again.") from exc
        return cls(api)

    @classmethod
    def sign_in(
        cls, root: Path, email: str, password: str, *, prompt_mfa: Callable[[], str] | None,
    ) -> tuple[Self, bool]:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        token_path = root / TOKEN_FILE
        token_path.parent.mkdir(mode=0o700, exist_ok=True)
        cache = str(token_path)
        api = Garmin(email, password, prompt_mfa=prompt_mfa)
        with _request(_LOGIN_REJECTED):
            api.login(cache)
        has_token = bool(api.client.di_token)
        if has_token:
            # The library's first save is best-effort; don't hide a token-store failure.
            _save_token(root, api)
        return cls(api), has_token

    @staticmethod
    def begin_login(root: Path, email: str, password: str) -> dict[str, object] | None:
        api = Garmin()
        # Never resume cached credentials in place of checking the submitted password.
        with _request(_LOGIN_REJECTED):
            result, state = api.client.login(email, password, return_on_mfa=True)
        if result == "needs_mfa":
            return state
        _save_token(root, api)
        return None

    @staticmethod
    def finish_login(root: Path, state: dict[str, object], code: str) -> None:
        api = Garmin()
        with _request(_LOGIN_REJECTED):
            api.resume_login(state, code)
        _save_token(root, api)

    def strength_activities(self, limit: int) -> list[RecentActivity]:
        with _request():
            items = self._api.get_activities(limit=limit, activitytype=FITNESS_EQUIPMENT, activitysubtype=STRENGTH)
        try:
            return _RECENT.validate_python(items.get("activityList") if isinstance(items, dict) else items, strict=True)
        except ValidationError:
            raise UpstreamError("Invalid Garmin activity page.") from None

    def strength_activity_page(self, start: date, end: date, offset: int) -> object:
        with _request():
            items: object = self._api.search_activities(
                start=offset,
                limit=20,
                startDate=start.isoformat(),
                endDate=end.isoformat(),
                activityType=FITNESS_EQUIPMENT,
                activitySubType=STRENGTH,
            )
        return items.get("activityList") if isinstance(items, dict) else items

    def read_exercise_sets(self, activity_id: int) -> ExerciseSets:
        with _request():
            raw = self._api.get_activity_exercise_sets(activity_id)
        try:
            # Edits send the whole payload back, including undocumented fields at every level.
            sets = _SETS.validate_python(raw, strict=True, extra="allow")
        except ValidationError:
            raise UpstreamError("Invalid Garmin exercise sets.") from None
        if sets.get("activityId", activity_id) != activity_id:
            raise UpstreamError("Invalid Garmin exercise sets.")
        return sets

    def _strength_activity(self, activity_id: int) -> _GarminActivity:
        # Garmin's ID validator accepts ints despite the API annotation.
        with _request():
            activity = self._api.get_activity(cast(str, activity_id))
        try:
            result = _GarminActivity.model_validate(activity, strict=True)
        except ValidationError:
            raise UpstreamError("Garmin returned invalid workout data.") from None
        if result.activityTypeDTO is None or result.activityTypeDTO.typeKey != STRENGTH:
            raise InputError("Activity {activity_id} is not a strength workout.", activity_id=activity_id)
        return result

    def activity_name(self, activity_id: int) -> str:
        return self._strength_activity(activity_id).activityName or ""

    def save_activity_name(self, activity_id: int, name: str) -> None:
        with _request():
            self._api.set_activity_name(str(activity_id), name)

    def read_activity_description(self, activity_id: int) -> str:
        return self._strength_activity(activity_id).description or ""

    def read_activity(self, activity_id: int) -> tuple[str, date, ActivityState]:
        activity = self._strength_activity(activity_id)
        started = (activity.summaryDTO and activity.summaryDTO.startTimeLocal) or activity.startTimeLocal
        if not started:
            raise UpstreamError("Garmin did not return the workout's local start time.")
        try:
            day = datetime.fromisoformat(started).date()
        except ValueError as exc:
            raise UpstreamError("Garmin did not return the workout's local start time.") from exc
        payload = self.read_exercise_sets(activity_id)
        if not any(row["setType"] == ACTIVE_SET for row in payload["exerciseSets"]):
            raise UpstreamError("Garmin did not return any recorded working sets.")
        title = activity.activityName or str(activity_id)
        return title, day, {"sets": payload, "description": activity.description or ""}

    def upload_program(self, payload: dict[str, object]) -> int:
        result = self._api.upload_workout(payload)
        try:
            return _WorkoutCreated.model_validate(result, strict=True).workoutId
        except ValidationError:
            raise UpstreamError("Missing Garmin workout ID") from None

    def push_program(self, workout_id: int) -> None:
        self._api.push_workout_to_device(workout_id)

    def save_sets(self, activity_id: int, sets: ExerciseSets) -> None:
        with _request():
            self._api.set_activity_exercise_sets(activity_id, {**sets, "activityId": activity_id})

    def save_description(self, activity_id: int, description: str) -> None:
        with _request():
            self._api.set_activity_description(cast(str, activity_id), description)


def _save_token(root: Path, api: Garmin) -> None:
    if not api.client.di_token:
        raise UpstreamError("Garmin did not return a session token to save.")
    path = root / TOKEN_FILE
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        api.client.dump(str(path))
    except (OSError, ValueError, *GARMIN_ERRORS) as exc:
        raise StorageError("Could not save the Garmin session locally.") from exc
