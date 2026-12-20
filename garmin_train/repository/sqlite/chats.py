from pathlib import Path

from garmin_train.repository.sqlite.database import read_transaction, write_transaction


def conversations(root: Path) -> list[tuple[str, str, str]]:
    with read_transaction(root) as db:
        return db.execute("""
            select chat, substr(question, 1, 90), created from coach_turns
            where id in (select min(id) from coach_turns group by chat)
            order by id desc
        """).fetchall()


def messages(root: Path, key: str) -> list[tuple[str, str]]:
    with read_transaction(root) as db:
        turns = db.execute("select question, answer from coach_turns where chat = ? order by id", (key,))
        result: list[tuple[str, str]] = []
        for question, answer in turns:
            result.extend((("user", question), ("assistant", answer)))
        return result


def save_turn(root: Path, key: str, question: str, answer: str) -> None:
    with write_transaction(root) as db:
        db.execute("insert into coach_turns (chat, question, answer) values (?, ?, ?)", (key, question, answer))
