import json
import re
from collections.abc import Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import cast

from flask import Flask, abort, flash, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue

from garmin_train.application.programs import DraftRow, draft, journal_draft, summaries
from garmin_train.application.workspace import Workspace
from garmin_train.i18n import tr
from garmin_train.web.common import require_activity
from garmin_train.web.constants.programs import MAX_EXERCISES, MAX_SETS


def _text(value: object, limit: int) -> bool:
    return isinstance(value, str) and len(value) <= limit and not re.search(r"[\ud800-\udfff]", value)


def _read_draft(raw: str) -> list[DraftRow]:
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
    return cast(list[DraftRow], rows)


def _entry(row: DraftRow, number: int) -> dict[str, object]:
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


def register(app: Flask, workspace: Workspace) -> None:
    library = workspace.library

    def builder(
        name: str = "",
        rows: Sequence[DraftRow] = (),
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
        rows: Sequence[DraftRow] = ()
        try:
            rows = _read_draft(request.form.get("exercises", ""))
            if not _text(name, 160) or not name.strip() or len(name.splitlines()) != 1:
                raise ValueError("Укажи название программы (до 160 символов, одной строкой).")
            name, exercises = library.parse(
                {"name": name, "exercises": [_entry(row, index) for index, row in enumerate(rows, 1)]}
            )
        except ValueError as error:
            return builder(name, rows, filename=filename, version=version, error=str(error), status=400)
        try:
            saved = library.save(filename, version, name, exercises)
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
        return render_template(
            "programs.html",
            today=date.today(),
            user=summaries(workspace, library.personal()),
            builtins=summaries(workspace, library.builtins()),
        )

    @app.route("/programs/new", methods=["GET", "POST"])
    def program_new() -> ResponseReturnValue:
        if request.method == "POST":
            return save()
        if (activity_id := request.args.get("activity_id")) is not None:
            if not re.fullmatch(r"[0-9]{1,19}", activity_id):
                abort(404)
            ident = int(activity_id)
            require_activity(ident)
            if (source := journal_draft(workspace, ident)) is None:
                abort(404)
            name, rows = source
            return builder(name, rows, source="Из локальной записи журнала")
        return builder()

    @app.route("/programs/<filename>/edit", methods=["GET", "POST"])
    def program_edit(filename: str) -> ResponseReturnValue:
        if (path := library.personal().get(filename)) is None:
            abort(404)
        if request.method == "POST":
            return save(filename)
        name, exercises, version = library.versioned(path)
        return builder(name, draft(exercises), filename=filename, version=version)

    @app.get("/programs/<filename>/duplicate")
    def program_duplicate(filename: str) -> tuple[str, int]:
        templates = library.templates()
        if (path := templates.get(filename)) is None:
            abort(404)
        name, exercises = library.load(str(path))
        return builder(f"{name} — копия", draft(exercises), source=f"Копия программы «{name}»")
