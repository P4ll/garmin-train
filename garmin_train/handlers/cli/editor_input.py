import os
import sys
from pathlib import Path
from shlex import quote

from garmin_train.i18n import terminal_text, tr
from garmin_train.services.ports import Garmin


def _shell_path(path: Path) -> str:
    absolute = str(path.absolute())
    if absolute == terminal_text(absolute):
        return quote(absolute)
    # Encode terminal controls without putting them in the copyable command.
    if absolute.endswith("\n"):
        # Only the home directory can end in a newline, which substitution would strip.
        absolute += "/."
    octets = "".join(f"\\0{byte:03o}" for byte in os.fsencode(absolute))
    return f"\"$(printf '%b' '{octets}')\""


def report_save(message: str, *, error: bool = False, recovery: Path | None = None) -> None:
    print(message, file=sys.stderr if error else sys.stdout, flush=True)
    if recovery:
        command = f"GARMIN_TRAIN_HOME={_shell_path(recovery.parent.parent)} uv run app.py restore {_shell_path(recovery)}"
        print(tr("Restore with: {command}", command=command), file=sys.stderr, flush=True)


def latest_activity_id(repository: Garmin) -> int | None:
    activities = repository.strength_activities(1)
    if activities:
        return int(activities[0]["activityId"])
    print(tr("No strength workouts found."))
    return None


def set_selection(fields: list[str], count: int) -> tuple[str, set[int], list[str]]:
    end = 1
    while end < len(fields) and (fields[end - 1].endswith(",") or fields[end].startswith(",")):
        end += 1
    target = " ".join(fields[:end])
    selected: set[int] = set()
    for token in target.split(","):
        raw_first, sep, raw_last = token.partition("-")
        try:
            first = int(raw_first)
            last = int(raw_last) if sep else first
        except ValueError:
            break
        if not 1 <= first <= last <= count:
            break
        selected.update(range(first - 1, last))
    else:
        return target, selected, fields[end:]
    raise ValueError(tr("Invalid set number or range: {token}.", token=target))
