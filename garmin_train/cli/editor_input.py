import sys

from garmin_train.i18n import tr


def report_save(message, *, error=False):
    print(message, file=sys.stderr if error else sys.stdout, flush=True)


def latest_activity_id(repository):
    activities = repository.strength_activities(1)
    if activities:
        return int(activities[0]["activityId"])
    print(tr("No strength workouts found."))
    return None


def set_selection(fields, count):
    end = 1
    while end < len(fields) and (fields[end - 1].endswith(",") or fields[end].startswith(",")):
        end += 1
    target = " ".join(fields[:end])
    selected = set()
    for token in target.split(","):
        first, sep, last = token.partition("-")
        try:
            first = int(first)
            last = int(last) if sep else first
        except ValueError:
            break
        if not 1 <= first <= last <= count:
            break
        selected.update(range(first - 1, last))
    else:
        return target, selected, fields[end:]
    raise ValueError(tr("Invalid set number or range: {token}.", token=target))
