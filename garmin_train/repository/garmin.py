from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Self, TypedDict, cast

from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectTooManyRequestsError,
)

from garmin_train.domain.activity import (
    ActivityState,
    ExerciseSets,
    RecentActivity,
    valid_activity_id,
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


class _ActivityType(TypedDict, total=False):
    typeKey: str


class _ActivitySummary(TypedDict, total=False):
    startTimeLocal: str | None


class _GarminActivity(TypedDict, total=False):
    activityTypeDTO: _ActivityType | None
    summaryDTO: _ActivitySummary | None
    startTimeLocal: str | None
    activityName: str | None
    description: str | None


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
        return cast(list[RecentActivity], items["activityList"] if isinstance(items, dict) else items)

    def strength_activity_page(self, start: date, end: date, offset: int) -> list[object] | None:
        with _request():
            items: object = self._api.search_activities(
                start=offset,
                limit=20,
                startDate=start.isoformat(),
                endDate=end.isoformat(),
                activityType=FITNESS_EQUIPMENT,
                activitySubType=STRENGTH,
            )
        return cast(list[object] | None, items.get("activityList") if isinstance(items, dict) else items)

    def read_exercise_sets(self, activity_id: int) -> object:
        with _request():
            return self._api.get_activity_exercise_sets(activity_id)

    def _strength_activity(self, activity_id: int) -> _GarminActivity:
        # Garmin's ID validator accepts ints despite the API annotation.
        with _request():
            activity = self._api.get_activity(cast(str, activity_id))
        if not isinstance(activity, dict):
            raise UpstreamError("Garmin returned invalid workout data.")
        if (activity.get("activityTypeDTO") or {}).get("typeKey") != STRENGTH:
            raise InputError("Activity {activity_id} is not a strength workout.", activity_id=activity_id)
        return cast(_GarminActivity, activity)

    def activity_name(self, activity_id: int) -> str:
        name = self._strength_activity(activity_id).get("activityName")
        if name is not None and not isinstance(name, str):
            raise UpstreamError("Invalid Garmin activity name.")
        return name or ""

    def save_activity_name(self, activity_id: int, name: str) -> None:
        with _request():
            self._api.set_activity_name(str(activity_id), name)

    def read_activity_description(self, activity_id: int) -> str:
        description = self._strength_activity(activity_id).get("description")
        if description is not None and not isinstance(description, str):
            raise UpstreamError("Invalid Garmin activity description.")
        return description or ""

    def read_activity(self, activity_id: int) -> tuple[str, date, ActivityState]:
        activity = self._strength_activity(activity_id)
        started = (activity.get("summaryDTO") or {}).get("startTimeLocal") or activity.get("startTimeLocal")
        if not isinstance(started, str):
            raise UpstreamError("Garmin did not return the workout's local start time.")
        try:
            day = datetime.fromisoformat(started).date()
        except ValueError as exc:
            raise UpstreamError("Garmin did not return the workout's local start time.") from exc
        payload = self.read_exercise_sets(activity_id)
        sets = payload.get("exerciseSets") if isinstance(payload, dict) else None
        if (
            not isinstance(sets, list)
            or not all(isinstance(s, dict) and s.get("setType") for s in sets)
            or not any(s["setType"] == ACTIVE_SET for s in sets)
        ):
            raise UpstreamError("Garmin did not return any recorded working sets.")
        title = activity.get("activityName") or str(activity_id)
        return (
            title,
            day,
            {
                "sets": cast(ExerciseSets, payload),
                "description": activity.get("description") or "",
            },
        )

    def upload_program(self, payload: dict[str, object]) -> int:
        result = self._api.upload_workout(payload)
        ident = result.get("workoutId") if isinstance(result, dict) else None
        if not valid_activity_id(ident):
            raise UpstreamError("Missing Garmin workout ID")
        return ident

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
