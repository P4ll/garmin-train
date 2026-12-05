import re

from garmin_train.i18n import language, tr
from garmin_train.repositories.files import exercise_catalog

MUSCLES = {
    "ABDUCTORS": "Abductors",
    "ABS": "Abs",
    "ADDUCTORS": "Adductors",
    "BICEPS": "Biceps",
    "CALVES": "Calves",
    "CHEST": "Chest",
    "FOREARM": "Forearms",
    "GLUTES": "Glutes",
    "HAMSTRINGS": "Hamstrings",
    "HIPS": "Hips",
    "LATS": "Lats",
    "LOWER_BACK": "Lower back",
    "OBLIQUES": "Obliques",
    "QUADS": "Quads",
    "SHOULDERS": "Shoulders",
    "TRAPS": "Traps",
    "TRICEPS": "Triceps",
}


def normalize(name):
    return re.sub(r"[\W_]+", " ", name.casefold().replace("ё", "е")).strip()


def format_code(code):
    return "/".join(filter(None, code))


def parse_code(raw, where):
    if not isinstance(raw, str):
        raise ValueError(tr("{where}: the Garmin code must be a string.", where=where))
    category, _, variant = raw.partition("/")
    code = category if variant in ("", category) else raw
    if code not in exercise_catalog():
        raise ValueError(tr("{where}: unknown Garmin code {code!r}; see catalog.", where=where, code=raw))
    return category, variant if "/" in code else None


def catalog_rows(query, muscle, sort):
    name_key = "name_ru" if language.get() == "ru" else "garmin_en"
    labels = {code: tr(label) for code, label in MUSCLES.items()}
    query = normalize(query)
    if muscle is not None:
        muscle_key = normalize(muscle)
        muscle = next((code for code, label in MUSCLES.items()
                       if muscle_key in (normalize(code), normalize(label), normalize(tr(label, locale="ru")))), None)
        if not muscle:
            raise ValueError(tr("Unknown muscle group. Available: {groups}", groups=", ".join(sorted(labels.values()))))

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
        name = normalize(row[name_key])
        if sort == "muscle":
            return not primary, normalize(labels[primary[0]]) if primary else "", name, row["code"]
        return name, row["code"]

    return [
        (row["code"], row[name_key], row["garmin_ru"] or "—", row["garmin_en"],
         ", ".join(labels[key] for key in primary) or "—",
         ", ".join(labels[key] for key in row["secondary"].split("|") if key) or "—")
        for row, primary in sorted(matches, key=sort_key)
    ]
