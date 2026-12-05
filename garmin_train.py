import argparse
import csv
import json
import logging
import os
import re
import sys
import tempfile
import tomllib
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import cache
from getpass import getpass
from itertools import groupby, zip_longest
from pathlib import Path
from shutil import get_terminal_size
from textwrap import wrap

from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)
from requests import RequestException

STRENGTH = "strength_training"
FITNESS_EQUIPMENT = "fitness_equipment"
NOTE_START = "[garmin-train]"
NOTE_END = "[/garmin-train]"
PROGRAMS_DIR = Path(__file__).resolve().with_name("programs")
WORKOUTS_DIR = PROGRAMS_DIR / "workouts"
CATALOG_PATH = Path(__file__).resolve().with_name("exercises.tsv")
SET_COUNT = re.compile(
    r"(?:\s*[:—–|]\s*|\s+-\s+)(?P<bare>\d+)\s*$|"
    r"(?:\s*[:—–|]\s*|\s+-\s+|\s+)(?P<count>\d+)\s*"
    r"(?:[xх×]\s*\d|подход(?:а|ов)?\b|sets?\b).*$",
    re.IGNORECASE,
)
SET_INDEX = re.compile(r"^(?:(?P<group>\d+(?:\s*[,–—-]\s*\d+)+)[.):]?|(?P<single>\d+)[.):])\s+")
MUSCLES = {
    "ABDUCTORS": "Отводящие мышцы бедра",
    "ABS": "Пресс",
    "ADDUCTORS": "Приводящие мышцы бедра",
    "BICEPS": "Бицепсы",
    "CALVES": "Икры",
    "CHEST": "Грудь",
    "FOREARM": "Предплечья",
    "GLUTES": "Ягодицы",
    "HAMSTRINGS": "Задняя поверхность бедра",
    "HIPS": "Мышцы тазобедренного сустава",
    "LATS": "Широчайшие",
    "LOWER_BACK": "Поясница",
    "OBLIQUES": "Косые мышцы пресса",
    "QUADS": "Квадрицепсы",
    "SHOULDERS": "Плечи",
    "TRAPS": "Трапеции",
    "TRICEPS": "Трицепсы",
}


@dataclass(frozen=True)
class Exercise:
    name: str
    count: int | None
    code: tuple[str, str | None] | None


def normalize(name):
    return re.sub(r"[\W_]+", " ", name.casefold().replace("ё", "е")).strip()


def format_code(code):
    return "/".join(filter(None, code))


def parse_code(raw, where):
    if not isinstance(raw, str):
        raise ValueError(f"{where}: код Garmin должен быть строкой.")
    category, _, variant = raw.partition("/")
    code = category if variant in ("", category) else raw
    if code not in exercise_catalog():
        raise ValueError(f"{where}: неизвестный код Garmin {raw!r}; см. catalog.")
    return category, variant if "/" in code else None


@cache
def exercise_catalog():
    with CATALOG_PATH.open(encoding="utf-8", newline="") as file:
        return {row["code"]: row for row in csv.DictReader(file, delimiter="\t")}


def show_catalog(query, muscle, sort, *, tsv=False):
    query = normalize(query)
    if muscle is not None:
        muscle_key = normalize(muscle)
        muscle = next((code for code, label in MUSCLES.items()
                       if muscle_key in (normalize(code), normalize(label))), None)
        if not muscle:
            raise ValueError("Неизвестная группа мышц. Доступно: " + ", ".join(sorted(MUSCLES.values())))

    matches = []
    for row in exercise_catalog().values():
        primary = row["primary"].split("|") if row["primary"] else []
        if muscle and muscle not in primary:
            continue
        if query and not any(query in normalize(row[key])
                             for key in ("code", "name_ru", "garmin_ru", "garmin_en", "aliases")):
            continue
        matches.append((row, primary))
    if not matches and not tsv:
        print("Упражнения не найдены.")
        return

    def sort_key(item):
        row, primary = item
        name = normalize(row["name_ru"])
        if sort == "muscle":
            return not primary, normalize(MUSCLES[primary[0]]) if primary else "", name, row["code"]
        return name, row["code"]

    rows = [
        (row["code"], row["name_ru"], row["garmin_ru"] or "—", row["garmin_en"],
         ", ".join(MUSCLES[key] for key in primary) or "—",
         ", ".join(MUSCLES[key] for key in row["secondary"].split("|") if key) or "—")
        for row, primary in sorted(matches, key=sort_key)
    ]
    if tsv:
        writer = csv.writer(sys.stdout, delimiter="\t", lineterminator="\n")
        writer.writerow(("Код Garmin", "Название", "Garmin (RU)", "Garmin (EN)",
                         "Основные мышцы", "Дополнительные мышцы"))
        writer.writerows(rows)
    else:
        print_catalog_table(rows, sort == "muscle")


def print_catalog_table(rows, grouped):
    width = min(132, get_terminal_size(fallback=(100, 24)).columns)
    left = width * 2 // 5
    right = width - left - 3
    wide = width >= 72
    separator = "─" * left + "─┼─" + "─" * right if wide else "─" * width

    def lines(fields, size):
        for field in fields:
            yield from wrap(field, width=size, break_on_hyphens=False)

    print(f"Упражнений: {len(rows)}")
    for group, items in groupby(rows, key=lambda row: row[4].partition(", ")[0] if grouped else ""):
        print()
        if group:
            for line in wrap(group if group != "—" else "Мышцы не указаны", width=width):
                print(line)
        if wide:
            print(f"{'Упражнение':<{left}} │ Garmin")
        print(separator)
        for code, title, garmin_ru, garmin_en, primary, secondary in items:
            exercise = (title, f"Основные: {primary}", f"Доп.: {secondary}")
            garmin = (code, f"RU: {garmin_ru}", f"EN: {garmin_en}")
            if wide:
                for a, b in zip_longest(lines(exercise, left), lines(garmin, right), fillvalue=""):
                    print(f"{a:<{left}} │ {b}".rstrip())
            else:
                for line in lines((*exercise, *garmin), width):
                    print(line)
            print(separator)


def parse_text_program(text, title, aliases):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if lines and re.match(r"^#+\s", lines[0]):
        title = lines.pop(0).lstrip("#").strip()
    if not lines:
        raise ValueError("Программа пуста. Вставь по одному упражнению на строку.")

    parsed = []
    refs = []
    has_group = False
    for number, line in enumerate(lines, 1):
        line = re.sub(r"^[-*•]\s+", "", line)
        index = SET_INDEX.match(line)
        refs.append((index["group"] or index["single"]) if index else None)
        if index:
            has_group |= index["group"] is not None
            line = line[index.end():]
        match = SET_COUNT.search(line)
        count = int(match["bare"] or match["count"]) if match else None
        name = line[:match.start()].strip() if match else line
        key = normalize(name)
        if not key or NOTE_START in name or NOTE_END in name or name.startswith("#"):
            raise ValueError(f"Строка {number}: нужно название упражнения.")
        if count == 0:
            raise ValueError(f"Строка {number}: число подходов должно быть больше нуля.")
        parsed.append((name, key, count))

    numbered = None
    if has_group or (all(refs) and all(count is None for _, _, count in parsed)):
        if not all(refs):
            raise ValueError("Укажи номера подходов на всех строках программы с диапазонами.")
        numbered = []
        for ref in refs:
            ranges = []
            for token in ref.split(","):
                bounds = re.split(r"[-–—]", token)
                first, last = int(bounds[0]), int(bounds[-1])
                if len(bounds) > 2 or not 1 <= first <= last:
                    raise ValueError(f"Неверный номер или диапазон подходов: {token.strip()}.")
                ranges.append((first, last))
            numbered.append(ranges)

    wanted = {key for _, key, _ in parsed if key not in aliases}
    matches = {}
    if wanted:
        for code, row in exercise_catalog().items():
            for label in (row["name_ru"], row["garmin_en"], *row["aliases"].split("|")):
                key = normalize(label)
                if key in wanted:
                    matches.setdefault(key, set()).add(code)
    exercises = []
    for name, key, count in parsed:
        if key in aliases:
            code = parse_code(aliases[key], name)
        else:
            options = matches.get(key, ())
            code = parse_code(next(iter(options)), name) if len(options) == 1 else None
        exercises.append(Exercise(name, count, code))
    return title, exercises, numbered


def load_program(path):
    with path.open("rb") as file:
        data = tomllib.load(file)
    name, entries = data.get("name"), data.get("exercises")
    if not isinstance(name, str) or not name.strip() or not isinstance(entries, list) or not entries:
        raise ValueError("В программе нужны name и хотя бы один блок [[exercises]].")
    exercises = []
    for number, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            raise ValueError(f"Упражнение {number}: нужен блок [[exercises]].")
        label, count, raw = entry.get("name"), entry.get("sets"), entry.get("garmin")
        if (not isinstance(label, str) or not label.strip() or len(label.splitlines()) != 1
                or NOTE_START in label or NOTE_END in label):
            raise ValueError(f"Упражнение {number}: name должен быть непустой строкой без переноса.")
        if type(count) is not int or count < 1:
            raise ValueError(f"Упражнение {number}: sets должен быть целым числом больше 0.")
        code = parse_code(raw, f"Упражнение {number}") if raw is not None else None
        exercises.append(Exercise(label.strip(), count, code))
    return name.strip(), exercises


def connect(root):
    cache = root / "tokens" / "garmin_tokens.json"
    if cache.is_file():
        api = Garmin()
        try:
            api.login(str(cache))
            return api
        except GarminConnectAuthenticationError:
            print("Сессия Garmin истекла. Войди заново.", file=sys.stderr)
    if not sys.stdin.isatty():
        raise ValueError("Для первого входа Garmin запусти команду в терминале.")
    api = Garmin(input("Email Garmin: ").strip(), getpass("Пароль Garmin: "),
                 prompt_mfa=lambda: input("Код Garmin: ").strip())
    api.login(str(cache))
    if api.client.di_token:
        # The library's first save is best-effort; don't hide a token-store failure.
        api.client.dump(str(cache))
    else:
        print("Garmin выдал временную сессию без сохраняемого токена.", file=sys.stderr)
    return api


def read_activity(api, activity_id):
    activity = api.get_activity(activity_id)
    if not isinstance(activity, dict) or (activity.get("activityTypeDTO") or {}).get("typeKey") != STRENGTH:
        raise ValueError(f"Активность {activity_id} не является силовой тренировкой.")
    started = (activity.get("summaryDTO") or {}).get("startTimeLocal") or activity.get("startTimeLocal")
    if not isinstance(started, str):
        raise ValueError("Garmin не вернул локальное время тренировки.")
    payload = api.get_activity_exercise_sets(activity_id)
    sets = payload.get("exerciseSets") if isinstance(payload, dict) else None
    if (not isinstance(sets, list) or not all(isinstance(s, dict) and s.get("setType") for s in sets)
            or not any(s["setType"] == "ACTIVE" for s in sets)):
        raise ValueError("Garmin не вернул список с записанными рабочими подходами.")
    title = activity.get("activityName") or str(activity_id)
    return title, datetime.fromisoformat(started).date(), {
        "sets": payload, "description": activity.get("description") or "",
    }


def exercise_code(exercise):
    category, name = exercise.get("category"), exercise.get("name")
    return category, None if name == category else name


def recorded_name(row):
    exercises = row.get("exercises") or []
    if not exercises:
        return "Неизвестно"
    primary = max(exercises, key=lambda e: e.get("probability") or 0)
    return "/".join(filter(None, exercise_code(primary))) or "Неизвестно"


def kg(weight):
    return None if weight in (None, -1) else weight / 1000


def propose(before, exercises, numbered=None):
    active = [i for i, row in enumerate(before["sets"]["exerciseSets"]) if row["setType"] == "ACTIVE"]
    if numbered is not None:
        assignments = dict.fromkeys(active)
        for choice, ranges in enumerate(numbered, 1):
            for first, last in ranges:
                if last > len(active):
                    raise ValueError(f"Подхода {last} нет: Garmin записал {len(active)} подходов.")
                for number in range(first, last + 1):
                    i = active[number - 1]
                    if assignments[i] is not None:
                        raise ValueError(f"Подход {number} указан больше одного раза.")
                    assignments[i] = choice
        return assignments
    missing = sum(ex.count is None for ex in exercises)
    remaining = len(active) - sum(ex.count or 0 for ex in exercises)
    if remaining < missing or (missing != 1 and remaining != missing):
        # shortcut: не угадывать сдвиг, пока нет надёжных отметок упражнений от часов.
        return dict.fromkeys(active)
    inferred = remaining if missing == 1 else 1
    ordered = (i for i, ex in enumerate(exercises, 1) for _ in range(ex.count or inferred))
    return dict(zip(active, ordered, strict=True))


def change_measurements(row, fields):
    updated = row.copy()
    if fields and fields[0] != ".":
        updated["repetitionCount"] = None if fields[0] == "-" else int(fields[0])
        if updated["repetitionCount"] is not None and updated["repetitionCount"] < 0:
            raise ValueError("Повторы должны быть неотрицательными.")
    if len(fields) == 2 and fields[1] != ".":
        if fields[1] == "-":
            updated["weight"] = -1
        else:
            try:
                grams = Decimal(fields[1].replace(",", ".")) * 1000
            except InvalidOperation as exc:
                raise ValueError("Вес должен быть числом в кг.") from exc
            if not grams.is_finite() or not 0 <= grams <= 10_000_000 or grams != grams.to_integral_value():
                raise ValueError("Вес должен быть от 0 до 10000 кг, с точностью до грамма.")
            updated["weight"] = int(grams)
    return updated


def with_note(description, lines):
    if NOTE_START in description or NOTE_END in description:
        first, sep, tail = description.partition(NOTE_START)
        if (not sep or (first and not first.endswith("\n\n")) or not tail.startswith("\n")
                or not tail.endswith(f"\n{NOTE_END}") or NOTE_START in tail or tail.count(NOTE_END) != 1):
            raise ValueError("Блок garmin-train в заметке изменён вручную. Исправь его в Garmin перед записью.")
        description = first.removesuffix("\n\n")
    if not lines:
        return description
    return (f"{description}\n\n" if description else "") + "\n".join([NOTE_START, *lines, NOTE_END])


def apply_program(before, rows, assignments, exercises):
    sets = rows.copy()
    names, notes = [], {}
    for number, (i, choice) in enumerate(assignments.items(), 1):
        row = rows[i]
        if choice is None:
            raise ValueError(f"Подход {number}: выбери упражнение или 0, чтобы оставить название Garmin.")
        if not choice:
            names.append(recorded_name(row))
            continue
        ex = exercises[choice - 1]
        names.append(ex.name)
        if ex.code is None:
            notes.setdefault(ex.name, []).append(str(number))
        elif [exercise_code(e) for e in row.get("exercises") or []] != [ex.code]:
            category, name = ex.code
            sets[i] = row | {"exercises": [{"category": category, "name": name, "probability": 100.0}]}
    lines = [f"{name} — подходы {', '.join(numbers)}" for name, numbers in notes.items()]
    return {"sets": before["sets"] | {"exerciseSets": sets},
            "description": with_note(before["description"], lines)}, names


def snapshot_values(state):
    def comparable(row):
        start = row.get("startTime")
        return (row["setType"], row.get("messageIndex"), row.get("wktStepIndex"),
                datetime.fromisoformat(start) if start else None, row.get("duration"),
                row.get("repetitionCount"), kg(row.get("weight")),
                [exercise_code(e) for e in row.get("exercises") or []])

    return [comparable(row) for row in state["sets"]["exerciseSets"]]


def write_and_check(api, activity_id, before, after):
    _, _, latest = read_activity(api, activity_id)
    if (latest["sets"]["exerciseSets"] != before["sets"]["exerciseSets"]
            or latest["description"] != before["description"]):
        raise ValueError("Тренировка изменилась во время предпросмотра. Открой её заново.")
    if before["sets"]["exerciseSets"] != after["sets"]["exerciseSets"]:
        api.set_activity_exercise_sets(activity_id, after["sets"] | {"activityId": activity_id})
    if before["description"] != after["description"]:
        api.set_activity_description(activity_id, after["description"])
    _, _, saved = read_activity(api, activity_id)
    if snapshot_values(saved) != snapshot_values(after) or saved["description"] != after["description"]:
        raise ValueError("Повторное чтение из Garmin не подтвердило правки. Проверь активность и резервную копию.")
    return saved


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


def review(api, root, activity_id, program, exercises, preview, *, aliases=None, numbered=None):
    title, day, before = read_activity(api, activity_id)
    assignments = propose(before, exercises, numbered)
    indices = list(assignments)
    original = before["sets"]["exerciseSets"]
    labels_only = aliases is not None
    rows = original if labels_only else original.copy()

    def show():
        print(f"{day} · {title} ({activity_id}) → {program}")
        for number, ex in enumerate(exercises, 1):
            target = format_code(ex.code) if ex.code else "в заметку; код Garmin не меняется"
            count = f" × {ex.count}" if ex.count is not None and numbered is None else ""
            print(f"  {number}: {ex.name}{count} ({target})")
        for number, (i, choice) in enumerate(assignments.items(), 1):
            row = rows[i]
            name = "?" if choice is None else exercises[choice - 1].name if choice else "без переименования"
            reps, weight = row.get("repetitionCount"), kg(row.get("weight"))
            print(f"  Подход {number}: {recorded_name(original[i])} → {name}; "
                  f"повт. {reps if reps is not None else '—'}, кг {weight if weight is not None else '—'}")
        if None in assignments.values():
            print("Подходы нельзя однозначно распределить по программе: укажи упражнение для подходов со знаком ?.")

    show()
    if preview:
        return
    if labels_only:
        print("Правка: ПОДХОД УПРАЖНЕНИЕ; 0 — оставить название Garmin. Вес и повторы не меняются.\n"
              "code УПРАЖНЕНИЕ КОД_GARMIN — связать название с каталогом.")
    else:
        print("Правка: ПОДХОД УПРАЖНЕНИЕ [ПОВТОРЫ [КГ]], 0 — оставить название Garmin, "
              ". — оставить значение, - — очистить.")
    print("show — предпросмотр, save — записать в Garmin, q — выйти.")
    while True:
        command = input("> ").split()
        if not command or command == ["show"]:
            show()
            continue
        if command == ["q"]:
            return
        try:
            if command == ["save"]:
                after, names = apply_program(before, rows, assignments, exercises)
                break
            if labels_only and command[0] == "code":
                if len(command) != 3 or not 1 <= (choice := int(command[1])) <= len(exercises):
                    raise ValueError("Введи code, номер упражнения и его код Garmin.")
                code = parse_code(command[2], f"Упражнение {choice}")
                key = normalize(exercises[choice - 1].name)
                aliases[key] = format_code(code)
                for i, ex in enumerate(exercises):
                    if normalize(ex.name) == key:
                        exercises[i] = replace(ex, code=code)
                show()
                continue
            if labels_only and len(command) > 2:
                raise ValueError("В этом режиме можно менять только упражнение: ПОДХОД УПРАЖНЕНИЕ.")
            if not 2 <= len(command) <= 4:
                raise ValueError("Введи номер подхода и номер упражнения; см. show.")
            number, choice = map(int, command[:2])
            if not 1 <= number <= len(indices) or not 0 <= choice <= len(exercises):
                raise ValueError("Нет такого подхода или упражнения; см. show.")
            i = indices[number - 1]
            if not labels_only:
                rows[i] = change_measurements(rows[i], command[2:])
            assignments[i] = choice
            show()
        except (ValueError, ArithmeticError) as exc:
            print(f"Ошибка: {exc}", file=sys.stderr)

    journal = WORKOUTS_DIR / f"{activity_id}.json"
    journal.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    prior = json.loads(journal.read_text(encoding="utf-8")) if journal.is_file() else None
    backup = save_json(root / "backups", {"activity_id": activity_id, "before": before,
                       "after": after, "prior": prior}, f"{activity_id}-")
    print(f"Резервная копия: {backup}")
    saved = write_and_check(api, activity_id, before, after)
    log = {"date": day.isoformat(), "program": program, "activity_id": activity_id, "sets": []}
    for number, (i, name) in enumerate(zip(indices, names, strict=True), 1):
        row = saved["sets"]["exerciseSets"][i]
        log["sets"].append([number, name, row.get("repetitionCount"), kg(row.get("weight")), row.get("duration")])
    save_json(journal.parent, log, f"{activity_id}-", journal)
    print(f"Garmin подтвердил запись: https://connect.garmin.com/modern/activity/{activity_id}")
    return True


def strength_activities(api, limit):
    items = api.get_activities(limit=limit, activitytype=FITNESS_EQUIPMENT, activitysubtype=STRENGTH)
    return items["activityList"] if isinstance(items, dict) else items


def program_files():
    return {path.stem: path for path in sorted(PROGRAMS_DIR.glob("*.txt")) if path.is_file()}


def latest(api, root, preview, *, text=None):
    items = strength_activities(api, 1)
    if not items:
        print("Силовые тренировки не найдены.")
        return
    activity = items[0]
    activity_id = int(activity["activityId"])
    title = activity.get("activityName") or "Силовая"
    print(f"Последняя силовая: {activity['startTimeLocal']} · {title} ({activity_id})")
    if text is None:
        print("Вставь программу: одно упражнение на строку, можно с номерами подходов. В конце введи отдельную точку.")
        lines = []
        while (line := input().strip()) != ".":
            lines.append(line)
        text = "\n".join(lines)
    path = root / "aliases.json"
    previous = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    aliases = previous.copy()
    program, exercises, numbered = parse_text_program(text, title, aliases)
    if (review(api, root, activity_id, program, exercises, preview, aliases=aliases, numbered=numbered)
            and aliases != previous):
        save_json(root, aliases, "aliases-", path)


def restore(api, backup_path):
    backup = json.loads(backup_path.read_text(encoding="utf-8"))
    activity_id = backup["activity_id"]
    if type(activity_id) is not int or activity_id < 1:
        raise ValueError("Неверный ID в резервной копии.")
    before, after = backup["before"], backup["after"]
    title, day, current = read_activity(api, activity_id)
    if (snapshot_values(current) not in (snapshot_values(before), snapshot_values(after))
            or current["description"] not in (before["description"], after["description"])):
        raise ValueError("После этой правки Garmin изменился. Восстановление могло бы её затереть.")
    if input(f"{day} · {title} ({activity_id}). Для отката введи restore: ").strip() != "restore":
        return
    write_and_check(api, activity_id, current, before)
    journal = WORKOUTS_DIR / f"{activity_id}.json"
    if backup["prior"] is None:
        journal.unlink(missing_ok=True)
    else:
        save_json(journal.parent, backup["prior"], f"{activity_id}-", journal)
    print("Исходные подходы и заметка подтверждены Garmin.")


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
    print(f"CSV: {path} ({len(workouts)} тренировок)")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Правка и экспорт силовых тренировок Garmin Connect.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("activities", help="Последние силовые тренировки и их ID.")
    commands.add_parser("programs", help="Показать сохранённые текстовые программы.")
    apply = commands.add_parser("apply", help="Применить сохранённую программу к последней силовой.")
    apply.add_argument("program", help="Имя файла в programs/ без .txt.")
    apply.add_argument("--preview", action="store_true", help="Только показать разбор, ничего не записывать.")
    recent = commands.add_parser("latest", help="Вставить программу и переименовать подходы последней силовой.")
    recent.add_argument("--preview", action="store_true", help="Только показать разбор, ничего не записывать.")
    catalog = commands.add_parser("catalog", help="Список упражнений Garmin, поиск и сортировка по мышцам.")
    catalog.add_argument("query", nargs="?", default="", help="Часть названия или кода.")
    catalog.add_argument("--muscle", help="Фильтр по основной мышце: русское название или код, например LATS.")
    catalog.add_argument("--sort", choices=("name", "muscle"), default="name", help="Сортировка по названию или первой основной мышце.")
    catalog.add_argument("--tsv", action="store_true", help="Вывести строки TSV вместо таблицы.")
    correction = commands.add_parser("review", help="Сопоставить подходы с программой.")
    correction.add_argument("activity_id", type=int)
    correction.add_argument("program", type=Path)
    correction.add_argument("--preview", action="store_true", help="Не запрашивать правки и ничего не записывать в Garmin.")
    recovery = commands.add_parser("restore", help="Откатить правку из резервной копии.")
    recovery.add_argument("backup", type=Path)
    report = commands.add_parser("export", help="CSV с подтверждёнными тренировками за период включительно.")
    report.add_argument("start", type=date.fromisoformat)
    report.add_argument("end", type=date.fromisoformat)
    report.add_argument("csv", type=Path)
    args = parser.parse_args(argv)
    root = Path(os.environ.get("GARMIN_TRAIN_HOME", "~/.local/share/garmin-train")).expanduser()
    logging.getLogger("garminconnect").setLevel(logging.CRITICAL)
    try:
        match args.command:
            case "catalog":
                show_catalog(args.query, args.muscle, args.sort, tsv=args.tsv)
            case "activities":
                items = strength_activities(connect(root), 20)
                if not items:
                    print("Силовые тренировки не найдены.")
                for activity in items:
                    print(f"{activity['activityId']}\t{activity['startTimeLocal']}\t{activity['activityName']}")
            case "programs":
                for name in program_files():
                    print(name)
            case "apply":
                path = program_files().get(args.program)
                if path is None:
                    raise ValueError(f"Нет программы {args.program!r}. Список программ: programs.")
                text = path.read_text(encoding="utf-8")
                latest(connect(root), root, args.preview, text=text)
            case "latest":
                latest(connect(root), root, args.preview)
            case "review":
                if args.activity_id < 1:
                    raise ValueError("ID тренировки должен быть больше нуля.")
                program, exercises = load_program(args.program)
                review(connect(root), root, args.activity_id, program, exercises, args.preview)
            case "restore":
                restore(connect(root), args.backup)
            case "export":
                export(args.start, args.end, args.csv)
    except (KeyboardInterrupt, EOFError):
        print("\nКоманда прервана.", file=sys.stderr)
        return 1
    except (ValueError, OSError, KeyError, GarminConnectAuthenticationError, GarminConnectConnectionError,
            GarminConnectTooManyRequestsError, RequestException) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
