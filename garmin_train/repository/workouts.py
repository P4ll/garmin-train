import json
from datetime import date
from sqlite3 import Connection
from typing import cast

from garmin_train.domain.workout import WorkoutLog, WorkoutSet
from garmin_train.i18n import tr


def save_workout(db: Connection, activity_id: int, log: WorkoutLog | None) -> None:
    if log is None:
        db.execute("delete from workouts where activity_id = ?", (activity_id,))
        return
    date, sets = log["date"], log["sets"]
    if (type(log["activity_id"]) is not int or log["activity_id"] != activity_id
            or not isinstance(date, str) or not isinstance(sets, list)):
        raise ValueError(tr("Invalid workout log"))
    details = {key: value for key, value in log.items() if key not in ("activity_id", "date", "sets")}
    db.execute("""insert into workouts (activity_id, date, details) values (?, ?, ?)
        on conflict (activity_id) do update set date = excluded.date, details = excluded.details""",
               (activity_id, date, json.dumps(details, allow_nan=False)))
    db.execute("delete from workout_sets where activity_id = ?", (activity_id,))
    db.executemany("insert into workout_sets (activity_id, position, payload) values (?, ?, ?)",
                   ((activity_id, position, json.dumps(row, allow_nan=False)) for position, row in enumerate(sets)))


def read_workouts(db: Connection, activity_id: int | None = None) -> dict[int, WorkoutLog]:
    where, params = ("", ()) if activity_id is None else (" where activity_id = ?", (activity_id,))
    logs: dict[int, WorkoutLog] = {
        ident: cast(WorkoutLog, {"activity_id": ident, "date": day, "sets": []} | json.loads(details))
        for ident, day, details in db.execute("select activity_id, date, details from workouts" + where, params)
    }
    for ident, payload in db.execute(
        "select activity_id, payload from workout_sets" + where + " order by activity_id, position", params,
    ):
        logs[ident]["sets"].append(cast(WorkoutSet, json.loads(payload)))
    return logs


def read_workout(db: Connection, activity_id: int) -> WorkoutLog | None:
    return read_workouts(db, activity_id).get(activity_id)


def workout_summaries(db: Connection, start: date, end: date) -> list[tuple[int, str, str]]:
    rows = db.execute(
        "select activity_id, date, details from workouts where date between ? and ? order by date, activity_id",
        (start.isoformat(), end.isoformat()),
    )
    return [(ident, day, cast(str, json.loads(details)["program"])) for ident, day, details in rows]


def journal_workouts(
    db: Connection, start: date, end: date, *, search: str = "", limit: int = -1, offset: int = 0,
) -> list[WorkoutLog]:
    clause = ""
    params = [start.isoformat(), end.isoformat()]
    if search:
        def fold(text: object) -> str:
            return str(text or "").casefold().replace("ё", "е")

        db.create_function("journal_fold", 1, fold, deterministic=True)
        clause = """and (instr(journal_fold(json_extract(details, '$.program')), ?) or exists (
            select 1 from workout_sets
            where activity_id = workouts.activity_id and instr(journal_fold(json_extract(payload, '$[1]')), ?)
        ))"""
        query = fold(search)
        params.extend((query, query))
    rows = db.execute(
        f"""select page.activity_id, page.date, page.details, sets.payload
            from (select activity_id, date, details from workouts where date between ? and ? {clause}
                  order by date desc, activity_id desc limit ? offset ?) as page
            left join workout_sets as sets on sets.activity_id = page.activity_id
            order by page.date desc, page.activity_id desc, sets.position""",
        (*params, limit, offset),
    )
    logs: dict[int, WorkoutLog] = {}
    for ident, day, details, payload in rows:
        if ident not in logs:
            logs[ident] = cast(WorkoutLog, {"activity_id": ident, "date": day, "sets": []} | json.loads(details))
        if payload is not None:
            logs[ident]["sets"].append(cast(WorkoutSet, json.loads(payload)))
    return list(logs.values())
