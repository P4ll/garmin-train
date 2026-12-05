import csv
import re
from functools import cache
from pathlib import Path


CATALOG_PATH = Path(__file__).resolve().parents[1] / "exercises.tsv"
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


def catalog_rows(query, muscle, sort):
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

    def sort_key(item):
        row, primary = item
        name = normalize(row["name_ru"])
        if sort == "muscle":
            return not primary, normalize(MUSCLES[primary[0]]) if primary else "", name, row["code"]
        return name, row["code"]

    return [
        (row["code"], row["name_ru"], row["garmin_ru"] or "—", row["garmin_en"],
         ", ".join(MUSCLES[key] for key in primary) or "—",
         ", ".join(MUSCLES[key] for key in row["secondary"].split("|") if key) or "—")
        for row, primary in sorted(matches, key=sort_key)
    ]
