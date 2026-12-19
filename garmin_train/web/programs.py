import json
import re
from collections.abc import Iterator, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import groupby
from pathlib import Path
from typing import TypedDict, cast

from flask import Flask, abort, flash, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue

from garmin_train.domain.activity import valid_activity_id
from garmin_train.domain.catalog import format_code
from garmin_train.domain.programs import Exercise
from garmin_train.i18n import tr
from garmin_train.repositories import files
from garmin_train.repositories.programs import (
    load_counted_program,
    load_versioned_program,
    parse_program,
    save_program,
    user_programs,
)
from garmin_train.web.constants.programs import MAX_EXERCISES, MAX_SETS


class _DraftRow(TypedDict):
    name: str
    code: str
    rest: str
    sets: list[list[str]]


def _measurements(row: dict[str, int | None]) -> list[str]:
    reps = weight = ""
    if "repetitionCount" in row:
        reps = "-" if row["repetitionCount"] is None else str(row["repetitionCount"])
    if "weight" in row:
        raw_weight = cast(int, row["weight"])
        weight = "-" if raw_weight == -1 else str(raw_weight / 1000)
    return [reps, weight]


def _draft(exercises: Sequence[Exercise]) -> list[_DraftRow]:
    return [
        {
            "name": exercise.name,
            "code": format_code(exercise.code) if exercise.code else "-",
            "rest": "" if exercise.rest_seconds is None else str(exercise.rest_seconds),
            "sets": [_measurements(row) for row in exercise.measurements]
            if exercise.measurements
            else [["", ""] for _ in range(cast(int, exercise.count))],
        }
        for exercise in exercises
    ]


def _journal_draft(root: Path, activity_id: str) -> tuple[str, list[_DraftRow]]:
    if not re.fullmatch(r"[0-9]{1,19}", activity_id):
        abort(404)
    ident = int(activity_id)
    if not valid_activity_id(ident) or (log := files.read_workout(root, ident)) is None:
        abort(404)
    catalog = files.exercise_catalog()
    note_only, keys = set(log.get("note_only") or ()), log.get("label_keys") or ()

    def rows() -> Iterator[tuple[tuple[str, str], list[str]]]:
        for index, (number, raw_label, reps, weight, _) in enumerate(log["sets"]):
            label = cast(str, raw_label)
            code = label if label in catalog else "-"
            if number in note_only:
                code = "-"
            elif code == "-" and index < len(keys) and (key := keys[index]):
                recorded = format_code(cast(Sequence[str | None], key[2:]))
                if recorded in catalog:
                    code = recorded
            if label == code and code in catalog:
                label = catalog[code]["name_ru"] or label
            yield (
                (label or "Упражнение без названия", code),
                [
                    "" if reps is None else str(reps),
                    "" if weight is None else str(weight),
                ],
            )

    exercises: list[_DraftRow] = [
        {"name": name, "code": code, "rest": "", "sets": [values for _, values in group]}
        for (name, code), group in groupby(rows(), key=lambda row: row[0])
    ]
    return log.get("program") or f"Тренировка {log['date']}", exercises


def _text(value: object, limit: int) -> bool:
    return isinstance(value, str) and len(value) <= limit and not re.search(r"[\ud800-\udfff]", value)


def _read_draft(raw: str) -> list[_DraftRow]:
    try:
        rows: object = json.loads(raw)
    except (ValueError, RecursionError):
        rows = None
    error = "Не удалось прочитать черновик упражнений."
    if not isinstance(rows, list) or len(rows) > MAX_EXERCISES:
        raise ValueError(error)
    for row in cast(list[object], rows):
        if (
            not isinstance(row, dict)
            or not _text(row.get("name"), 200)
            or not _text(row.get("code"), 200)
            or not _text(row.get("rest"), 16)
        ):
            raise ValueError(error)
        sets = row.get("sets")
        if not isinstance(sets, list) or not 1 <= len(sets) <= MAX_SETS:
            raise ValueError(error)
        for pair in sets:
            if not isinstance(pair, list) or len(pair) != 2 or not all(_text(value, 40) for value in pair):
                raise ValueError(error)
    return cast(list[_DraftRow], rows)


def _entry(row: _DraftRow, number: int) -> dict[str, object]:
    entry: dict[str, object] = {"name": row["name"].strip(), "garmin": row["code"], "sets": len(row["sets"])}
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
            raise ValueError(
                f"Упражнение {number}, подход {index}: {tr('Weight must be a number in kg.')}"
            ) from None
    entry["reps"] = reps
    entry["weight_kg"] = weights
    return entry


def register(app: Flask, root: Path) -> None:
    def builder(
        name: str = "",
        rows: Sequence[_DraftRow] = (),
        *,
        filename: str | None = None,
        version: str = "",
        error: str | None = None,
        source: str | None = None,
        status: int = 200,
    ) -> tuple[str, int]:
        if len(rows) > MAX_EXERCISES or any(len(row["sets"]) > MAX_SETS for row in rows):
            raise ValueError("В конструкторе доступно до 100 упражнений и до 100 подходов на упражнение.")
        return render_template(
            "program_builder.html",
            name=name,
            rows=rows,
            filename=filename,
            version=version,
            error=error,
            source=source,
            status=status,
            max_sets=MAX_SETS,
            max_exercises=MAX_EXERCISES,
        ), status

    def save(filename: str | None = None) -> ResponseReturnValue:
        name, version = request.form.get("name", ""), request.form.get("version", "")
        rows: Sequence[_DraftRow] = ()
        try:
            rows = _read_draft(request.form.get("exercises", ""))
            if not _text(name, 160) or not name.strip() or len(name.splitlines()) != 1:
                raise ValueError("Укажи название программы (до 160 символов, одной строкой).")
            name, exercises = parse_program(
                {"name": name, "exercises": [_entry(row, index) for index, row in enumerate(rows, 1)]}, root
            )
        except ValueError as error:
            return builder(name, rows, filename=filename, version=version, error=str(error), status=400)
        try:
            saved = save_program(root, filename, version, name, exercises)
        except FileExistsError:
            return builder(name, rows, error="Имя файла уже занято. Повтори сохранение.", status=409)
        if saved is None:
            return builder(
                name,
                rows,
                filename=filename,
                version=version,
                error="Программа изменилась после открытия. Открой актуальную версию в новой вкладке.",
                status=409,
            )
        flash("Программа сохранена. Её можно выбрать в календаре.", "success")
        return redirect(url_for("programs_list"), 303)

    @app.get("/programs")
    def programs_list() -> str:
        def summaries(paths: dict[str, Path]) -> Iterator[tuple[str, str, list[Exercise] | None]]:
            for filename, path in paths.items():
                try:
                    name, exercises = load_counted_program(root, str(path))
                except (OSError, ValueError):
                    yield filename, path.stem, None
                else:
                    yield filename, name, exercises

        return render_template(
            "programs.html",
            today=date.today(),
            user=summaries(user_programs(root)),
            builtins=summaries(files.program_template_paths()),
        )

    @app.route("/programs/new", methods=["GET", "POST"])
    def program_new() -> ResponseReturnValue:
        if request.method == "POST":
            return save()
        if (activity_id := request.args.get("activity_id")) is not None:
            name, rows = _journal_draft(root, activity_id)
            return builder(name, rows, source="Из локальной записи журнала")
        return builder()

    @app.route("/programs/<filename>/edit", methods=["GET", "POST"])
    def program_edit(filename: str) -> ResponseReturnValue:
        if (path := user_programs(root).get(filename)) is None:
            abort(404)
        if request.method == "POST":
            return save(filename)
        name, exercises, version = load_versioned_program(path, root)
        return builder(name, _draft(exercises), filename=filename, version=version)

    @app.get("/programs/<filename>/duplicate")
    def program_duplicate(filename: str) -> tuple[str, int]:
        templates = files.program_template_paths() | user_programs(root)
        if (path := templates.get(filename)) is None:
            abort(404)
        name, exercises = load_counted_program(root, str(path))
        return builder(f"{name} — копия", _draft(exercises), source=f"Копия программы «{name}»")
