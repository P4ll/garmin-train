import json
from collections.abc import Iterable
from pathlib import Path
from typing import cast

from garmin_train.domain.workout import WorkoutLog
from garmin_train.repositories.files import training_database


def save_corrections(root: Path, pairs: Iterable[tuple[str, str]]) -> None:
    with training_database(root) as db:
        db.execute("""create table if not exists editor_corrections (
            source text not null,
            target text not null,
            primary key (source, target)
        )""")
        db.executemany("insert or ignore into editor_corrections (source, target) values (?, ?)", pairs)


def editor_history(
    root: Path, prior: WorkoutLog, title: str, *, suggestions: bool
) -> tuple[WorkoutLog | None, dict[str, str]]:
    with training_database(root) as db:
        previous = db.execute(
            """select activity_id, date, details from workouts
               where (date, activity_id) < (?, ?)
               order by (json_extract(details, '$.program') = ?) desc, date desc, activity_id desc limit 1""",
            (prior["date"], prior["activity_id"], title),
        ).fetchone()
        log = None
        if previous:
            ident, day, details = previous
            sets = db.execute(
                "select payload from workout_sets where activity_id = ? order by position", (ident,)
            )
            log = cast(
                WorkoutLog,
                {"activity_id": ident, "date": day, "sets": [json.loads(row[0]) for row in sets]}
                | json.loads(details),
            )
        remembered = {}
        if (
            suggestions
            and db.execute("select 1 from sqlite_master where name = 'editor_corrections'").fetchone()
        ):
            remembered = dict(
                db.execute("""select source, min(target) from editor_corrections
                                           group by source having count(*) = 1""")
            )
    return log, remembered
