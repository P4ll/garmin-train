from datetime import datetime
from pathlib import Path

from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)
from requests import RequestException

from garmin_train.domain.activity import STRENGTH
from garmin_train.i18n import tr

FITNESS_EQUIPMENT = "fitness_equipment"
TOKEN_FILE = Path("tokens/garmin_tokens.json")

GARMIN_ERRORS = (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
    RequestException,
)


class ExpiredSessionError(Exception):
    """Garmin rejected the cached session."""


class GarminRepository:
    errors = GARMIN_ERRORS

    @staticmethod
    def is_rate_limit(exc):
        return (
            isinstance(exc, GarminConnectTooManyRequestsError)
            or getattr(getattr(exc, "response", None), "status_code", None) == 429
        )

    def __init__(self, api):
        self._api = api

    @classmethod
    def resume(cls, root):
        cache = root / TOKEN_FILE
        if not cache.is_file():
            return None
        api = Garmin()
        try:
            api.login(str(cache))
        except GarminConnectAuthenticationError as exc:
            raise ExpiredSessionError from exc
        return cls(api)

    @classmethod
    def sign_in(cls, root, email, password, *, prompt_mfa):
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        token_path = root / TOKEN_FILE
        token_path.parent.mkdir(mode=0o700, exist_ok=True)
        cache = str(token_path)
        api = Garmin(email, password, prompt_mfa=prompt_mfa)
        api.login(cache)
        has_token = bool(api.client.di_token)
        if has_token:
            # The library's first save is best-effort; don't hide a token-store failure.
            api.client.dump(cache)
        return cls(api), has_token

    @staticmethod
    def begin_login(root, email, password):
        api = Garmin()
        # Never resume cached credentials in place of checking the submitted password.
        result, state = api.client.login(email, password, return_on_mfa=True)
        if result == "needs_mfa":
            return state
        _save_token(root, api)
        return None

    @staticmethod
    def finish_login(root, state, code):
        api = Garmin()
        api.resume_login(state, code)
        _save_token(root, api)

    def strength_activities(self, limit):
        items = self._api.get_activities(limit=limit, activitytype=FITNESS_EQUIPMENT, activitysubtype=STRENGTH)
        return items["activityList"] if isinstance(items, dict) else items

    def strength_activity_page(self, start, end, offset):
        items = self._api.search_activities(
            start=offset,
            limit=20,
            startDate=start.isoformat(),
            endDate=end.isoformat(),
            activityType=FITNESS_EQUIPMENT,
            activitySubType=STRENGTH,
        )
        return items.get("activityList") if isinstance(items, dict) else items

    def read_exercise_sets(self, activity_id):
        return self._api.get_activity_exercise_sets(activity_id)

    def _strength_activity(self, activity_id):
        activity = self._api.get_activity(activity_id)
        if not isinstance(activity, dict) or (activity.get("activityTypeDTO") or {}).get("typeKey") != STRENGTH:
            raise ValueError(tr("Activity {activity_id} is not a strength workout.", activity_id=activity_id))
        return activity

    def read_activity_description(self, activity_id):
        description = self._strength_activity(activity_id).get("description")
        if description is not None and not isinstance(description, str):
            raise ValueError(tr("Invalid Garmin activity description."))
        return description or ""

    def read_activity(self, activity_id):
        activity = self._strength_activity(activity_id)
        started = (activity.get("summaryDTO") or {}).get("startTimeLocal") or activity.get("startTimeLocal")
        if not isinstance(started, str):
            raise ValueError(tr("Garmin did not return the workout's local start time."))
        payload = self.read_exercise_sets(activity_id)
        sets = payload.get("exerciseSets") if isinstance(payload, dict) else None
        if (
            not isinstance(sets, list)
            or not all(isinstance(s, dict) and s.get("setType") for s in sets)
            or not any(s["setType"] == "ACTIVE" for s in sets)
        ):
            raise ValueError(tr("Garmin did not return any recorded working sets."))
        title = activity.get("activityName") or str(activity_id)
        return (
            title,
            datetime.fromisoformat(started).date(),
            {
                "sets": payload,
                "description": activity.get("description") or "",
            },
        )

    def upload_program(self, payload):
        result = self._api.upload_workout(payload)
        ident = result.get("workoutId") if isinstance(result, dict) else None
        if type(ident) is not int or ident <= 0:
            raise ValueError("Missing Garmin workout ID")
        return ident

    def push_program(self, workout_id):
        self._api.push_workout_to_device(workout_id)

    def save_sets(self, activity_id, sets):
        self._api.set_activity_exercise_sets(activity_id, sets | {"activityId": activity_id})

    def save_description(self, activity_id, description):
        self._api.set_activity_description(activity_id, description)


def _save_token(root, api):
    if not api.client.di_token:
        raise ValueError("Garmin не выдал токен для сохранения входа.")
    path = root / TOKEN_FILE
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    api.client.dump(str(path))
