import json
import sys
from dataclasses import replace

from . import storage
from .activity import apply_program, change_measurements, kg, propose, recorded_name, snapshot_values
from .catalog import format_code, normalize, parse_code
from .garmin import read_activity, strength_activities, write_and_check
from .programs import parse_text_program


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

    journal = storage.WORKOUTS_DIR / f"{activity_id}.json"
    journal.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    prior = json.loads(journal.read_text(encoding="utf-8")) if journal.is_file() else None
    backup = storage.save_json(root / "backups", {"activity_id": activity_id, "before": before,
                       "after": after, "prior": prior}, f"{activity_id}-")
    print(f"Резервная копия: {backup}")
    saved = write_and_check(api, activity_id, before, after)
    log = {"date": day.isoformat(), "program": program, "activity_id": activity_id, "sets": []}
    for number, (i, name) in enumerate(zip(indices, names, strict=True), 1):
        row = saved["sets"]["exerciseSets"][i]
        log["sets"].append([number, name, row.get("repetitionCount"), kg(row.get("weight")), row.get("duration")])
    storage.save_json(journal.parent, log, f"{activity_id}-", journal)
    print(f"Garmin подтвердил запись: https://connect.garmin.com/modern/activity/{activity_id}")
    return True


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
        storage.save_json(root, aliases, "aliases-", path)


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
    journal = storage.WORKOUTS_DIR / f"{activity_id}.json"
    if backup["prior"] is None:
        journal.unlink(missing_ok=True)
    else:
        storage.save_json(journal.parent, backup["prior"], f"{activity_id}-", journal)
    print("Исходные подходы и заметка подтверждены Garmin.")
