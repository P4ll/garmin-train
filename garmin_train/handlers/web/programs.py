import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, NotRequired, TypedDict

from fastapi import HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import (
    BaseModel,
    Field,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    field_validator,
)

from garmin_train.errors import InputError
from garmin_train.handlers.web.common import (
    flash,
    render,
    require_activity,
    url_for,
)
from garmin_train.handlers.web.constants.programs import MAX_EXERCISES, MAX_SETS
from garmin_train.handlers.web.dependencies import Fields, JournalDep, LibraryDep
from garmin_train.i18n import tr
from garmin_train.models.program import DraftRow
from garmin_train.services.programs.programs import (
    Library,
    draft,
    journal_draft,
    summaries,
)

_Cell = Annotated[str, Field(max_length=40)]


class _ProgramForm(BaseModel):
    name: Annotated[str, Field(max_length=160)]
    version: str

    @field_validator("name")
    @classmethod
    def _single_line(cls, name: str) -> str:
        if not name.strip() or len(name.splitlines()) != 1 or re.search(r"[\ud800-\udfff]", name):
            raise ValueError("Expected a non-empty program name on one line.")
        return name


_ACTIVITY_ID: TypeAdapter[str] = TypeAdapter(Annotated[str, StringConstraints(pattern=r"^[0-9]{1,19}$")])


@dataclass(frozen=True)
class _SubmittedRow(DraftRow):
    name: Annotated[str, Field(max_length=200)]
    code: Annotated[str, Field(max_length=200)]
    rest: Annotated[str, Field(max_length=16)]
    sets: Annotated[list[tuple[_Cell, _Cell]], Field(min_length=1, max_length=MAX_SETS)]


_DRAFT_ROWS: TypeAdapter[list[_SubmittedRow]] = TypeAdapter(
    Annotated[list[_SubmittedRow], Field(max_length=MAX_EXERCISES)]
)


def _read_draft(raw: str) -> Sequence[DraftRow]:
    try:
        return _DRAFT_ROWS.validate_json(raw, strict=True)
    except (ValidationError, UnicodeError):
        raise ValueError("Не удалось прочитать черновик упражнений.") from None


class _ProgramEntry(TypedDict):
    name: str
    garmin: str
    sets: int
    rest_seconds: NotRequired[int]
    reps: list[int | str]
    weight_kg: list[Decimal | str]


def _entry(row: DraftRow, number: int) -> _ProgramEntry:
    reps: list[int | str] = []
    weights: list[Decimal | str] = []
    entry: _ProgramEntry = {
        "name": row.name.strip(), "garmin": row.code, "sets": len(row.sets), "reps": reps, "weight_kg": weights,
    }
    if rest := row.rest.strip():
        if not re.fullmatch(r"[0-9]+", rest):
            raise ValueError(f"Упражнение {number}: отдых должен быть целым числом секунд от 0.")
        entry["rest_seconds"] = int(rest)
    for index, (rep, weight) in enumerate(row.sets, 1):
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
    if len(rows) > MAX_EXERCISES or any(len(row.sets) > MAX_SETS for row in rows):
        raise InputError("В конструкторе доступно до 100 упражнений и до 100 подходов на упражнение.")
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


def programs_list(request: Request, library: LibraryDep) -> Response:
    return render(
        request, "programs.html",
        today=date.today(),
        user=summaries(library, library.personal()),
        builtins=summaries(library, library.builtins()),
    )


def program_new(request: Request, form: Fields, library: LibraryDep, journal: JournalDep) -> Response:
    if request.method == "POST":
        return _save(request, form, library)
    if (activity_id := request.query_params.get("activity_id")) is not None:
        try:
            ident = int(_ACTIVITY_ID.validate_python(activity_id, strict=True))
        except ValidationError:
            raise HTTPException(404) from None
        require_activity(ident)
        if (source := journal_draft(journal, ident)) is None:
            raise HTTPException(404)
        name, rows = source
        return _builder(request, name, rows, source="Из локальной записи журнала")
    return _builder(request)


def program_edit(request: Request, form: Fields, library: LibraryDep, filename: str) -> Response:
    if (path := library.personal().get(filename)) is None:
        raise HTTPException(404)
    if request.method == "POST":
        return _save(request, form, library, filename)
    name, exercises, version = library.versioned(path)
    return _builder(request, name, draft(exercises), filename=filename, version=version)


def program_duplicate(request: Request, library: LibraryDep, filename: str) -> Response:
    templates = library.templates()
    if (path := templates.get(filename)) is None:
        raise HTTPException(404)
    name, exercises = library.load(str(path))
    return _builder(request, f"{name} — копия", draft(exercises), source=f"Копия программы «{name}»")


def _save(request: Request, form: Fields, library: Library, filename: str | None = None) -> Response:
    name, version = form.get("name", ""), form.get("version", "")
    rows: Sequence[DraftRow] = ()
    try:
        rows = _read_draft(form.get("exercises", ""))
        values = _ProgramForm.model_validate({"name": name, "version": version}, strict=True)
        name, exercises = library.parse(
            {"name": values.name, "exercises": [_entry(row, index) for index, row in enumerate(rows, 1)]}
        )
    except ValidationError:
        return _builder(
            request, name, rows, filename=filename, version=version,
            error="Укажи название программы (до 160 символов, одной строкой).", status=400,
        )
    except ValueError as error:
        return _builder(request, name, rows, filename=filename, version=version, error=str(error), status=400)
    try:
        saved = library.save(filename, values.version, name, exercises)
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
