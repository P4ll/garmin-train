import json
import re
from collections.abc import Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import cast

from fastapi import HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from garmin_train.actions.programs import DraftRow, draft, journal_draft, summaries
from garmin_train.actions.workspace import Workspace
from garmin_train.handlers.web.common import (
    flash,
    render,
    require_activity,
    url_for,
)
from garmin_train.handlers.web.constants.programs import MAX_EXERCISES, MAX_SETS
from garmin_train.handlers.web.dependencies import Fields, WorkspaceDep
from garmin_train.i18n import tr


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


def _builder(
    request: Request,
    name: str = "",
    rows: Sequence[DraftRow] = (),
    *,
    filename: str | None = None,
    version: str = "",
    error: str | None = None,
    source: str | None = None,
    status: int = 200,
) -> Response:
    if len(rows) > MAX_EXERCISES or any(len(row["sets"]) > MAX_SETS for row in rows):
        raise ValueError("В конструкторе доступно до 100 упражнений и до 100 подходов на упражнение.")
    return render(
        request, "program_builder.html", status,
        name=name,
        rows=rows,
        filename=filename,
        version=version,
        error=error,
        source=source,
        status=status,
        max_sets=MAX_SETS,
        max_exercises=MAX_EXERCISES,
    )


def programs_list(request: Request, workspace: WorkspaceDep) -> Response:
    return render(
        request, "programs.html",
        today=date.today(),
        user=summaries(workspace, workspace.library.personal()),
        builtins=summaries(workspace, workspace.library.builtins()),
    )


def program_new(request: Request, form: Fields, workspace: WorkspaceDep) -> Response:
    if request.method == "POST":
        return _save(request, form, workspace)
    if (activity_id := request.query_params.get("activity_id")) is not None:
        if not re.fullmatch(r"[0-9]{1,19}", activity_id):
            raise HTTPException(404)
        ident = int(activity_id)
        require_activity(ident)
        if (source := journal_draft(workspace, ident)) is None:
            raise HTTPException(404)
        name, rows = source
        return _builder(request, name, rows, source="Из локальной записи журнала")
    return _builder(request)


def program_edit(request: Request, form: Fields, workspace: WorkspaceDep, filename: str) -> Response:
    if (path := workspace.library.personal().get(filename)) is None:
        raise HTTPException(404)
    if request.method == "POST":
        return _save(request, form, workspace, filename)
    name, exercises, version = workspace.library.versioned(path)
    return _builder(request, name, draft(exercises), filename=filename, version=version)


def program_duplicate(request: Request, workspace: WorkspaceDep, filename: str) -> Response:
    templates = workspace.library.templates()
    if (path := templates.get(filename)) is None:
        raise HTTPException(404)
    name, exercises = workspace.library.load(str(path))
    return _builder(request, f"{name} — копия", draft(exercises), source=f"Копия программы «{name}»")


def _save(request: Request, form: Fields, workspace: Workspace, filename: str | None = None) -> Response:
    name, version = form.get("name", ""), form.get("version", "")
    rows: Sequence[DraftRow] = ()
    try:
        rows = _read_draft(form.get("exercises", ""))
        if not _text(name, 160) or not name.strip() or len(name.splitlines()) != 1:
            raise ValueError("Укажи название программы (до 160 символов, одной строкой).")
        name, exercises = workspace.library.parse(
            {"name": name, "exercises": [_entry(row, index) for index, row in enumerate(rows, 1)]}
        )
    except ValueError as error:
        return _builder(request, name, rows, filename=filename, version=version, error=str(error), status=400)
    try:
        saved = workspace.library.save(filename, version, name, exercises)
    except FileExistsError:
        return _builder(request, name, rows, error="Имя файла уже занято. Повтори сохранение.", status=409)
    if saved is None:
        return _builder(
            request, name,
            rows,
            filename=filename,
            version=version,
            error="Программа изменилась после открытия. Открой актуальную версию в новой вкладке.",
            status=409,
        )
    flash(request, "Программа сохранена. Её можно выбрать в календаре.", "success")
    return RedirectResponse(url_for(request, "programs_list"), 303)
