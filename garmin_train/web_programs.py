import json
import os
import re
import tomllib
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from itertools import count, groupby
from pathlib import Path
from tempfile import NamedTemporaryFile

from flask import abort, flash, redirect, render_template, request, url_for

from garmin_train.catalog import format_code
from garmin_train.i18n import tr
from garmin_train.programs import format_toml, load_counted_program, parse_program
from garmin_train.repositories import files

_FILENAME = re.compile(r"[a-zа-яё0-9][a-zа-яё0-9_-]{0,63}\.toml")
_MAX_EXERCISES = 100
_MAX_SETS = 100


def _directory(root):
    path = root.resolve() / "programs"
    if path.is_symlink() or path == files.PROGRAMS_DIR.resolve():
        return None
    return path


def user_programs(root):
    directory = _directory(root)
    if directory is None or not directory.is_dir():
        return {}
    reserved = {name.casefold() for name in files.program_template_paths()}
    return {path.name: path for path in sorted(directory.iterdir())
            if _FILENAME.fullmatch(path.name) and path.name.casefold() not in reserved
            and not path.is_symlink() and path.is_file()}


def _new_path(directory, name):
    stem = re.sub(r"[^a-zа-яё0-9_-]+", "-", name.casefold()).strip("_-")[:64] or "program"
    if re.fullmatch(r"con|prn|aux|nul|(?:com|lpt)[0-9]", stem):
        stem = f"program-{stem}"
    occupied = {path.name.casefold() for path in directory.iterdir()} | {
        f"{Path(filename).stem.casefold()}.toml" for filename in files.program_template_paths()
    }
    filename = f"{stem}.toml"
    for number in count(2):
        if filename not in occupied:
            return directory / filename
        suffix = f"-{number}"
        filename = f"{stem[:64 - len(suffix)]}{suffix}.toml"


def _save(root, filename, version, name, text):
    with files._lock(root / ".programs.lock"):
        if (directory := _directory(root)) is None:
            raise OSError("Папка программ должна находиться в локальном хранилище.")
        directory.mkdir(mode=0o700, exist_ok=True)
        if not filename:
            path = _new_path(directory, name)
            files.write_program(path, text)
            return path.name
        path = user_programs(root).get(filename)
        if path is None or sha256(path.read_bytes()).hexdigest() != version:
            return None
        temporary = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as file:
                temporary = Path(file.name)
                file.write(text)
                file.flush()
                os.fsync(file.fileno())
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return filename


def _measurements(row):
    reps = weight = ""
    if "repetitionCount" in row:
        reps = "-" if row["repetitionCount"] is None else str(row["repetitionCount"])
    if "weight" in row:
        weight = "-" if row["weight"] == -1 else str(row["weight"] / 1000)
    return [reps, weight]


def _draft(exercises):
    return [{
        "name": exercise.name,
        "code": format_code(exercise.code) if exercise.code else "-",
        "rest": "" if exercise.rest_seconds is None else str(exercise.rest_seconds),
        "sets": [_measurements(row) for row in exercise.measurements] if exercise.measurements else
        [["", ""] for _ in range(exercise.count)],
    } for exercise in exercises]


def _journal_draft(root, activity_id):
    if not re.fullmatch(r"[0-9]{1,19}", activity_id) or not 0 < int(activity_id) < 2**63:
        abort(404)
    if (log := files.read_workout(root, int(activity_id))) is None:
        abort(404)
    catalog = files.exercise_catalog()
    note_only, keys = set(log.get("note_only") or ()), log.get("label_keys") or ()

    def rows():
        for index, (number, label, reps, weight, _) in enumerate(log["sets"]):
            code = label if label in catalog else "-"
            if number in note_only:
                code = "-"
            elif code == "-" and index < len(keys) and keys[index]:
                recorded = format_code(keys[index][2:])
                if recorded in catalog:
                    code = recorded
            if label == code and code in catalog:
                label = catalog[code]["name_ru"] or label
            yield (label or "Упражнение без названия", code), [
                "" if reps is None else str(reps), "" if weight is None else str(weight),
            ]

    exercises = [{"name": name, "code": code, "rest": "", "sets": [values for _, values in group]}
                 for (name, code), group in groupby(rows(), key=lambda row: row[0])]
    return log.get("program") or f"Тренировка {log['date']}", exercises


def _text(value, limit):
    return isinstance(value, str) and len(value) <= limit and not re.search(r"[\ud800-\udfff]", value)


def _read_draft(raw):
    try:
        rows = json.loads(raw)
    except (ValueError, RecursionError):
        rows = None
    error = "Не удалось прочитать черновик упражнений."
    if not isinstance(rows, list) or len(rows) > _MAX_EXERCISES:
        raise ValueError(error)
    for row in rows:
        if (not isinstance(row, dict) or not _text(row.get("name"), 200)
                or not _text(row.get("code"), 200) or not _text(row.get("rest"), 16)):
            raise ValueError(error)
        sets = row.get("sets")
        if not isinstance(sets, list) or not 1 <= len(sets) <= _MAX_SETS:
            raise ValueError(error)
        for pair in sets:
            if not isinstance(pair, list) or len(pair) != 2 or not all(_text(value, 40) for value in pair):
                raise ValueError(error)
    return rows


def _entry(row, number):
    entry = {"name": row["name"].strip(), "garmin": row["code"], "sets": len(row["sets"])}
    if rest := row["rest"].strip():
        if not re.fullmatch(r"[0-9]+", rest):
            raise ValueError(f"Упражнение {number}: отдых должен быть целым числом секунд от 0.")
        entry["rest_seconds"] = int(rest)
    reps, weights = [], []
    for index, (rep, weight) in enumerate(row["sets"], 1):
        rep, weight = rep.strip() or ".", weight.strip() or "."
        try:
            reps.append(rep if rep in (".", "-") else int(rep))
        except ValueError:
            raise ValueError(f"Упражнение {number}, подход {index}: {tr('Reps must be an integer.')}") from None
        try:
            weights.append(weight if weight in (".", "-") else Decimal(weight.replace(",", ".")))
        except InvalidOperation:
            raise ValueError(f"Упражнение {number}, подход {index}: {tr('Weight must be a number in kg.')}") from None
    return entry | {"reps": reps, "weight_kg": weights}


def register(app, root):
    def builder(name="", rows=(), *, filename=None, version="", error=None, source=None, status=200):
        if len(rows) > _MAX_EXERCISES or any(len(row["sets"]) > _MAX_SETS for row in rows):
            raise ValueError("В конструкторе доступно до 100 упражнений и до 100 подходов на упражнение.")
        return render_template("program_builder.html", name=name, rows=rows, filename=filename, version=version,
                               error=error, source=source, status=status,
                               max_sets=_MAX_SETS, max_exercises=_MAX_EXERCISES), status

    def save(filename=None):
        name, version = request.form.get("name", ""), request.form.get("version", "")
        rows = ()
        try:
            rows = _read_draft(request.form.get("exercises", ""))
            if not _text(name, 160) or not name.strip() or len(name.splitlines()) != 1:
                raise ValueError("Укажи название программы (до 160 символов, одной строкой).")
            name, exercises = parse_program({"name": name, "exercises": [
                _entry(row, index) for index, row in enumerate(rows, 1)
            ]}, root)
        except ValueError as error:
            return builder(name, rows, filename=filename, version=version, error=str(error), status=400)
        try:
            saved = _save(root, filename, version, name, format_toml(name, exercises))
        except FileExistsError:
            return builder(name, rows, error="Имя файла уже занято. Повтори сохранение.", status=409)
        if saved is None:
            return builder(name, rows, filename=filename, version=version,
                           error="Программа изменилась после открытия. Открой актуальную версию в новой вкладке.",
                           status=409)
        flash("Программа сохранена. Её можно выбрать в календаре.", "success")
        return redirect(url_for("programs_list"), 303)

    @app.get("/programs")
    def programs_list():
        def summaries(paths):
            for filename, path in paths.items():
                try:
                    name, exercises = load_counted_program(root, str(path))
                except (OSError, ValueError):
                    yield filename, path.stem, None
                else:
                    yield filename, name, len(exercises)

        return render_template("programs.html", user=summaries(user_programs(root)),
                               builtins=summaries(files.program_template_paths()))

    @app.route("/programs/new", methods=["GET", "POST"])
    def program_new():
        if request.method == "POST":
            return save()
        if (activity_id := request.args.get("activity_id")) is not None:
            name, rows = _journal_draft(root, activity_id)
            return builder(name, rows, source="Из локальной записи журнала")
        return builder()

    @app.route("/programs/<filename>/edit", methods=["GET", "POST"])
    def program_edit(filename):
        if (path := user_programs(root).get(filename)) is None:
            abort(404)
        if request.method == "POST":
            return save(filename)
        data = path.read_bytes()
        name, exercises = parse_program(tomllib.loads(data.decode("utf-8")), root)
        return builder(name, _draft(exercises), filename=filename, version=sha256(data).hexdigest())

    @app.get("/programs/<filename>/duplicate")
    def program_duplicate(filename):
        templates = files.program_template_paths() | user_programs(root)
        if (path := templates.get(filename)) is None:
            abort(404)
        name, exercises = load_counted_program(root, str(path))
        return builder(f"{name} — копия", _draft(exercises), source=f"Копия программы «{name}»")
