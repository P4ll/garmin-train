from datetime import date

from flask import abort

from garmin_train.application.plan import valid_activity_id


def require_activity(activity_id: int) -> None:
    if not valid_activity_id(activity_id):
        abort(404)


def parse_day(value: str) -> date:
    day = date.fromisoformat(value)
    if not 2000 <= day.year <= 9998:
        raise ValueError("Выбери дату с 2000 по 9998 год.")
    return day
