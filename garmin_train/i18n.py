import json
from contextvars import ContextVar
from functools import cache
from pathlib import Path

language = ContextVar("language", default="en")


@cache
def _russian():
    path = Path(__file__).with_name("locales") / "ru.json"
    return json.loads(path.read_text(encoding="utf-8"))


def tr(text, *, locale=None, **values):
    if (locale or language.get()) == "ru":
        text = _russian().get(text, text)
    return text.format(**values) if values else text
