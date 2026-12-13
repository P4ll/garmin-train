import json

from garmin_train.repositories.files import training_database


def save_corrections(root, pairs):
    with training_database(root) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS editor_corrections (
            source TEXT NOT NULL,
            target TEXT NOT NULL,
            PRIMARY KEY (source, target)
        )""")
        db.executemany("INSERT OR IGNORE INTO editor_corrections (source, target) VALUES (?, ?)", pairs)


def editor_history(root, prior, title, *, suggestions):
    with training_database(root) as db:
        previous = db.execute(
            """SELECT activity_id, date, details FROM workouts
               WHERE (date, activity_id) < (?, ?)
               ORDER BY (json_extract(details, '$.program') = ?) DESC, date DESC, activity_id DESC LIMIT 1""",
            (prior["date"], prior["activity_id"], title),
        ).fetchone()
        log = None
        if previous:
            ident, day, details = previous
            sets = db.execute(
                "SELECT payload FROM workout_sets WHERE activity_id = ? ORDER BY position", (ident,)
            )
            log = {"date": day, "sets": [json.loads(row[0]) for row in sets]} | json.loads(details)
        remembered = {}
        if (
            suggestions
            and db.execute("SELECT 1 FROM sqlite_master WHERE name = 'editor_corrections'").fetchone()
        ):
            remembered = dict(
                db.execute("""SELECT source, min(target) FROM editor_corrections
                                           GROUP BY source HAVING count(*) = 1""")
            )
    return log, remembered
