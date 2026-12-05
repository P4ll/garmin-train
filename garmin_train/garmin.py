import sys
from datetime import datetime
from getpass import getpass

from garminconnect import Garmin, GarminConnectAuthenticationError

from .activity import snapshot_values


STRENGTH = "strength_training"
FITNESS_EQUIPMENT = "fitness_equipment"


def connect(root):
    cache = root / "tokens" / "garmin_tokens.json"
    if cache.is_file():
        api = Garmin()
        try:
            api.login(str(cache))
            return api
        except GarminConnectAuthenticationError:
            print("Сессия Garmin истекла. Войди заново.", file=sys.stderr)
    if not sys.stdin.isatty():
        raise ValueError("Для первого входа Garmin запусти команду в терминале.")
    api = Garmin(input("Email Garmin: ").strip(), getpass("Пароль Garmin: "),
                 prompt_mfa=lambda: input("Код Garmin: ").strip())
    api.login(str(cache))
    if api.client.di_token:
        # The library's first save is best-effort; don't hide a token-store failure.
        api.client.dump(str(cache))
    else:
        print("Garmin выдал временную сессию без сохраняемого токена.", file=sys.stderr)
    return api


def read_activity(api, activity_id):
    activity = api.get_activity(activity_id)
    if not isinstance(activity, dict) or (activity.get("activityTypeDTO") or {}).get("typeKey") != STRENGTH:
        raise ValueError(f"Активность {activity_id} не является силовой тренировкой.")
    started = (activity.get("summaryDTO") or {}).get("startTimeLocal") or activity.get("startTimeLocal")
    if not isinstance(started, str):
        raise ValueError("Garmin не вернул локальное время тренировки.")
    payload = api.get_activity_exercise_sets(activity_id)
    sets = payload.get("exerciseSets") if isinstance(payload, dict) else None
    if (not isinstance(sets, list) or not all(isinstance(s, dict) and s.get("setType") for s in sets)
            or not any(s["setType"] == "ACTIVE" for s in sets)):
        raise ValueError("Garmin не вернул список с записанными рабочими подходами.")
    title = activity.get("activityName") or str(activity_id)
    return title, datetime.fromisoformat(started).date(), {
        "sets": payload, "description": activity.get("description") or "",
    }


def write_and_check(api, activity_id, before, after):
    _, _, latest = read_activity(api, activity_id)
    if (latest["sets"]["exerciseSets"] != before["sets"]["exerciseSets"]
            or latest["description"] != before["description"]):
        raise ValueError("Тренировка изменилась во время предпросмотра. Открой её заново.")
    if before["sets"]["exerciseSets"] != after["sets"]["exerciseSets"]:
        api.set_activity_exercise_sets(activity_id, after["sets"] | {"activityId": activity_id})
    if before["description"] != after["description"]:
        api.set_activity_description(activity_id, after["description"])
    _, _, saved = read_activity(api, activity_id)
    if snapshot_values(saved) != snapshot_values(after) or saved["description"] != after["description"]:
        raise ValueError("Повторное чтение из Garmin не подтвердило правки. Проверь активность и резервную копию.")
    return saved


def strength_activities(api, limit):
    items = api.get_activities(limit=limit, activitytype=FITNESS_EQUIPMENT, activitysubtype=STRENGTH)
    return items["activityList"] if isinstance(items, dict) else items
