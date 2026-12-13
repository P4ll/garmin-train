from datetime import date

from garmin_train.i18n import tr


def _csv_text(text):
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def _csv_rows(workouts):
    yield ("date", "activity_id", "program", "set", "exercise", "reps", "weight_kg", "duration_sec")
    for log in workouts:
        for number, name, reps, weight, duration in log["sets"]:
            yield (
                log["date"],
                log["activity_id"],
                _csv_text(log["program"]),
                number,
                _csv_text(name),
                reps,
                weight,
                duration,
            )


def export(logs, start, end, path, write_csv):
    if end < start:
        raise ValueError(tr("The end date is before the start date."))
    workouts = [log for log in logs if start <= date.fromisoformat(log["date"]) <= end]
    if not workouts:
        raise ValueError(tr("No saved workouts in this date range."))
    workouts.sort(key=lambda log: (log["date"], log["activity_id"]))
    write_csv(path, _csv_rows(workouts))
    return len(workouts)
