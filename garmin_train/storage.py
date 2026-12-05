import csv
import json
import os
import tempfile
from datetime import date
from pathlib import Path


PROGRAMS_DIR = Path(__file__).resolve().parents[1] / "programs"
WORKOUTS_DIR = PROGRAMS_DIR / "workouts"


def program_files():
    return {path.stem: path for path in sorted(PROGRAMS_DIR.glob("*.txt")) if path.is_file()}


def save_json(directory, value, prefix, target=None):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    content = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, prefix=prefix,
                                     suffix=".json" if target is None else ".tmp", delete=False) as file:
        file.write(content + "\n")
        file.flush()
        os.fsync(file.fileno())
    path = Path(file.name)
    if target is not None:
        path.replace(target)
        return target
    return path


def csv_text(text):
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def export(start, end, path):
    if end < start:
        raise ValueError("Конец периода раньше начала.")
    workouts = []
    for file in WORKOUTS_DIR.glob("*.json"):
        log = json.loads(file.read_text(encoding="utf-8"))
        if start <= date.fromisoformat(log["date"]) <= end:
            workouts.append(log)
    if not workouts:
        raise ValueError("Нет сохранённых тренировок за этот период.")
    with path.open("x", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["date", "activity_id", "program", "set", "exercise", "reps", "weight_kg", "duration_sec"])
        for log in sorted(workouts, key=lambda row: (row["date"], row["activity_id"])):
            for number, name, reps, weight, duration in log["sets"]:
                writer.writerow([log["date"], log["activity_id"], csv_text(log["program"]),
                                 number, csv_text(name), reps, weight, duration])
    return len(workouts)
