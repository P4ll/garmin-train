import argparse
import logging
import os
import sys
from datetime import date
from pathlib import Path

from garminconnect import (
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)
from requests import RequestException

from garmin_train import handlers


def main(argv=None):
    parser = argparse.ArgumentParser(description="Правка и экспорт силовых тренировок Garmin Connect.")
    commands = parser.add_subparsers(required=True)
    commands.add_parser("activities", help="Последние силовые тренировки и их ID.").set_defaults(handler=handlers.list_activities)
    commands.add_parser("programs", help="Показать сохранённые текстовые программы.").set_defaults(handler=handlers.list_programs)
    apply = commands.add_parser("apply", help="Применить сохранённую программу к последней силовой.")
    apply.add_argument("program", help="Имя файла в programs/ без .txt.")
    apply.add_argument("--preview", action="store_true", help="Только показать разбор, ничего не записывать.")
    apply.set_defaults(handler=handlers.apply_program)
    recent = commands.add_parser("latest", help="Вставить программу и переименовать подходы последней силовой.")
    recent.add_argument("--preview", action="store_true", help="Только показать разбор, ничего не записывать.")
    recent.set_defaults(handler=handlers.review_latest)
    catalog = commands.add_parser("catalog", help="Список упражнений Garmin, поиск и сортировка по мышцам.")
    catalog.add_argument("query", nargs="?", default="", help="Часть названия или кода.")
    catalog.add_argument("--muscle", help="Фильтр по основной мышце: русское название или код, например LATS.")
    catalog.add_argument("--sort", choices=("name", "muscle"), default="name", help="Сортировка по названию или первой основной мышце.")
    catalog.add_argument("--tsv", action="store_true", help="Вывести строки TSV вместо таблицы.")
    catalog.set_defaults(handler=handlers.search_catalog)
    correction = commands.add_parser("review", help="Сопоставить подходы с программой.")
    correction.add_argument("activity_id", type=int)
    correction.add_argument("program", type=Path)
    correction.add_argument("--preview", action="store_true", help="Не запрашивать правки и ничего не записывать в Garmin.")
    correction.set_defaults(handler=handlers.review_activity)
    recovery = commands.add_parser("restore", help="Откатить правку из резервной копии.")
    recovery.add_argument("backup", type=Path)
    recovery.set_defaults(handler=handlers.restore_activity)
    report = commands.add_parser("export", help="CSV с подтверждёнными тренировками за период включительно.")
    report.add_argument("start", type=date.fromisoformat)
    report.add_argument("end", type=date.fromisoformat)
    report.add_argument("csv", type=Path)
    report.set_defaults(handler=handlers.export_workouts)
    args = parser.parse_args(argv)
    root = Path(os.environ.get("GARMIN_TRAIN_HOME", "~/.local/share/garmin-train")).expanduser()
    logging.getLogger("garminconnect").setLevel(logging.CRITICAL)
    try:
        args.handler(args, root)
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
