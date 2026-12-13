from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from sqlite3 import Connection

from garmin_train.repositories.files import training_database


@contextmanager
def _chat_database(root: Path) -> Iterator[Connection]:
    with training_database(root) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS coach_turns (
            id INTEGER PRIMARY KEY, chat TEXT NOT NULL, question TEXT NOT NULL, answer TEXT NOT NULL,
            created TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )""")
        yield db


def conversations(root: Path) -> list[tuple[str, str, str]]:
    with _chat_database(root) as db:
        return db.execute("""
            SELECT chat, substr(question, 1, 90), created FROM coach_turns
            WHERE id IN (SELECT min(id) FROM coach_turns GROUP BY chat)
            ORDER BY id DESC
        """).fetchall()


def messages(root: Path, key: str) -> list[tuple[str, str]]:
    with _chat_database(root) as db:
        turns = db.execute("SELECT question, answer FROM coach_turns WHERE chat = ? ORDER BY id", (key,))
        result: list[tuple[str, str]] = []
        for question, answer in turns:
            result.extend((("user", question), ("assistant", answer)))
        return result


def save_turn(root: Path, key: str, question: str, answer: str) -> None:
    with _chat_database(root) as db:
        db.execute("INSERT INTO coach_turns (chat, question, answer) VALUES (?, ?, ?)", (key, question, answer))
