from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from sqlite3 import Connection

from garmin_train.repositories.files import training_database


@contextmanager
def _chat_database(root: Path) -> Iterator[Connection]:
    with training_database(root) as db:
        db.execute("""create table if not exists coach_turns (
            id integer primary key, chat text not null, question text not null, answer text not null,
            created text not null default (datetime('now', 'localtime'))
        )""")
        yield db


def conversations(root: Path) -> list[tuple[str, str, str]]:
    with _chat_database(root) as db:
        return db.execute("""
            select chat, substr(question, 1, 90), created from coach_turns
            where id in (select min(id) from coach_turns group by chat)
            order by id desc
        """).fetchall()


def messages(root: Path, key: str) -> list[tuple[str, str]]:
    with _chat_database(root) as db:
        turns = db.execute("select question, answer from coach_turns where chat = ? order by id", (key,))
        result: list[tuple[str, str]] = []
        for question, answer in turns:
            result.extend((("user", question), ("assistant", answer)))
        return result


def save_turn(root: Path, key: str, question: str, answer: str) -> None:
    with _chat_database(root) as db:
        db.execute("insert into coach_turns (chat, question, answer) values (?, ?, ?)", (key, question, answer))
