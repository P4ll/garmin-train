import sys

from garmin_train.i18n import tr
from garmin_train.repositories.garmin import GarminRepository


def report_save(message: str, *, error: bool = False) -> None:
    print(message, file=sys.stderr if error else sys.stdout, flush=True)


def latest_activity_id(repository: GarminRepository) -> int | None:
    activities = repository.strength_activities(1)
    if activities:
        return int(activities[0]["activityId"])
    print(tr("No strength workouts found."))
    return None


def set_selection(fields: list[str], count: int) -> tuple[str, set[int], list[str]]:
    end = 1
    while end < len(fields) and (fields[end - 1].endswith(",") or fields[end].startswith(",")):
        end += 1
    target = " ".join(fields[:end])
    selected: set[int] = set()
    for token in target.split(","):
        raw_first, sep, raw_last = token.partition("-")
        try:
            first = int(raw_first)
            last = int(raw_last) if sep else first
        except ValueError:
            break
        if not 1 <= first <= last <= count:
            break
        selected.update(range(first - 1, last))
    else:
        return target, selected, fields[end:]
    raise ValueError(tr("Invalid set number or range: {token}.", token=target))
