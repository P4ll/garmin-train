from contextlib import contextmanager

from garmin_train.repositories.files import training_database


@contextmanager
def _chat_database(root):
    with training_database(root) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS coach_turns (
            id INTEGER PRIMARY KEY, chat TEXT NOT NULL, question TEXT NOT NULL, answer TEXT NOT NULL,
            created TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )""")
        yield db


def conversations(root):
    with _chat_database(root) as db:
        return db.execute("""
            SELECT chat, substr(question, 1, 90), created FROM coach_turns
            WHERE id IN (SELECT min(id) FROM coach_turns GROUP BY chat)
            ORDER BY id DESC
        """).fetchall()


def messages(root, key):
    with _chat_database(root) as db:
        turns = db.execute("SELECT question, answer FROM coach_turns WHERE chat = ? ORDER BY id", (key,))
        result = []
        for question, answer in turns:
            result.extend((("user", question), ("assistant", answer)))
        return result


def save_turn(root, key, question, answer):
    with _chat_database(root) as db:
        db.execute("INSERT INTO coach_turns (chat, question, answer) VALUES (?, ?, ?)", (key, question, answer))
