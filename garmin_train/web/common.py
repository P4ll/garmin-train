from datetime import date
from pathlib import Path

from garmin_train.repositories.constants.garmin import GARMIN_ERRORS
from garmin_train.repositories.garmin import (
    ExpiredSessionError,
    GarminRepository,
)


def parse_day(value: str) -> date:
    day = date.fromisoformat(value)
    if not date(2000, 1, 1) <= day < date(9999, 1, 1):
        raise ValueError("Выбери дату с 2000 по 9998 год.")
    return day


def connect_garmin(root: Path) -> GarminRepository:
    try:
        repository = GarminRepository.resume(root)
    except ExpiredSessionError:
        repository = None
    except GARMIN_ERRORS:
        raise ValueError("Не удалось подключиться к Garmin. Проверь соединение и повтори.") from None
    if repository is None:
        raise ValueError("Войди в Garmin в разделе «Настройки».")
    return repository
