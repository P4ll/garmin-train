from datetime import datetime
from decimal import Decimal, InvalidOperation


NOTE_START = "[garmin-train]"
NOTE_END = "[/garmin-train]"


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
