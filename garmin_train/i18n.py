import json
import re
from contextvars import ContextVar
from functools import cache
from pathlib import Path

language = ContextVar("language", default="en")
_TERMINAL_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def terminal_text(value: object) -> str:
    return _TERMINAL_CONTROLS.sub(lambda match: repr(match[0])[1:-1], str(value))


@cache
def _russian() -> dict[str, str]:
    path = Path(__file__).with_name("locales") / "ru.json"
    return json.loads(path.read_text(encoding="utf-8"))


def tr(text: str, *, locale: str | None = None, **values: object) -> str:
    if (locale or language.get()) == "ru":
        text = _russian().get(text, text)
    return text.format(**values) if values else text
