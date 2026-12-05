import csv
import sys
from itertools import groupby, zip_longest
from shutil import get_terminal_size
from textwrap import wrap

from . import review, storage
from .catalog import catalog_rows
from .garmin import connect, strength_activities
from .programs import load_program


def list_activities(_args, root):
    items = strength_activities(connect(root), 20)
    if not items:
        print("Силовые тренировки не найдены.")
    for activity in items:
        print(f"{activity['activityId']}\t{activity['startTimeLocal']}\t{activity['activityName']}")


def list_programs(_args, _root):
    for name in storage.program_files():
        print(name)


def apply_program(args, root):
    path = storage.program_files().get(args.program)
    if path is None:
        raise ValueError(f"Нет программы {args.program!r}. Список программ: programs.")
    text = path.read_text(encoding="utf-8")
    review.latest(connect(root), root, args.preview, text=text)


def review_latest(args, root):
    review.latest(connect(root), root, args.preview)


def review_activity(args, root):
    if args.activity_id < 1:
        raise ValueError("ID тренировки должен быть больше нуля.")
    program, exercises = load_program(args.program)
    review.review(connect(root), root, args.activity_id, program, exercises, args.preview)


def restore_activity(args, root):
    review.restore(connect(root), args.backup)


def export_workouts(args, _root):
    count = storage.export(args.start, args.end, args.csv)
    print(f"CSV: {args.csv} ({count} тренировок)")


def search_catalog(args, _root):
    rows = catalog_rows(args.query, args.muscle, args.sort)
    if not rows and not args.tsv:
        print("Упражнения не найдены.")
        return
    if args.tsv:
        writer = csv.writer(sys.stdout, delimiter="\t", lineterminator="\n")
        writer.writerow(("Код Garmin", "Название", "Garmin (RU)", "Garmin (EN)",
                         "Основные мышцы", "Дополнительные мышцы"))
        writer.writerows(rows)
    else:
        _print_catalog_table(rows, args.sort == "muscle")


def _print_catalog_table(rows, grouped):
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
