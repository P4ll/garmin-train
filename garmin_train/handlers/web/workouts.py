from pathlib import Path
from secrets import compare_digest
from typing import Annotated, Literal

from fastapi import HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, BeforeValidator, Field, ValidationError, field_validator

from garmin_train.errors import (
    ApplicationError,
    ConflictError,
    InputError,
    StorageError,
    UpstreamError,
)
from garmin_train.handlers.web.common import (
    flash,
    render,
    render_error,
    require_activity,
    url_for,
)
from garmin_train.handlers.web.dependencies import (
    Fields,
    GarminDep,
    JournalDep,
    WorkspaceDep,
)
from garmin_train.models.calendar import week_start
from garmin_train.models.editor import RenamePreview
from garmin_train.services.programs.catalog import suggestions
from garmin_train.services.workouts import editor, rename
from garmin_train.services.workouts.restore import restore
from garmin_train.services.workspace import Workspace


class _RenameForm(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=160), BeforeValidator(str.strip)]
    target: Literal["journal", "garmin", "confirm"]
    original: str | None = None
    version: str | None = None

    @field_validator("name")
    @classmethod
    def _printable(cls, name: str) -> str:
        if not name.isprintable():
            raise ValueError("Expected a printable workout name.")
        return name


class _RestoreForm(BaseModel):
    backup: str
    confirm: Annotated[int, Field(gt=0), BeforeValidator(int)]


def _render_editor(
    request: Request, form: Fields, edit: editor.WorkoutEdit, edit_url: str, message: str | None = None
) -> Response:
    return render(
        request, "edit_workout.html", 400 if message else 200,
        title=edit.prior.get("program") or edit.workout[0],
        day=edit.day,
        version=edit.version,
        form=form,
        calendar_url=url_for(request, "index", week=week_start(edit.day)),
        message=message,
        edit_url=edit_url,
        templates=edit.templates,
        program=edit.program,
        **edit.review(),
    )


def search_exercises(store: JournalDep, q: str = "") -> dict[str, object]:
    return suggestions(store, q.strip(), limit=12)


def rename_workout(
    request: Request, form: Fields, journal: JournalDep, garmin: GarminDep, activity_id: int
) -> Response:
    require_activity(activity_id)
    back_url = url_for(request, "workout_detail", activity_id=activity_id)

    try:
        values = _RenameForm.model_validate(
            {
                "name": form.get("name", ""), "target": form.get("target"),
                "original": form.get("original"), "version": form.get("version"),
            },
            strict=True,
        )
    except ValidationError as error:
        message = (
            "Выбери, где изменить название тренировки."
            if error.errors(include_input=False)[0]["loc"] == ("target",)
            else "Укажи название тренировки одной строкой, до 160 символов."
        )
        return render_error(request, InputError(message), back_url=back_url)

    try:
        result = rename.rename_workout(
            journal, garmin, activity_id, values.name, values.target, values.original, values.version
        )
    except ApplicationError as exc:
        return render_error(request, exc, back_url=back_url)
    if result is None:
        raise HTTPException(404)
    if isinstance(result, RenamePreview):
        return render(
            request, "rename_workout.html", log=result.log, current=result.current, name=values.name,
            version=result.version, back_url=back_url,
        )
    flash(request, "Название подтверждено в Garmin и журнале." if result else "Название сохранено в журнале.", "success")
    return RedirectResponse(back_url, 303)


def edit_activity(request: Request, form: Fields, workspace: WorkspaceDep, activity_id: int) -> Response:
    require_activity(activity_id)
    filename = request.query_params.get("program")
    edit = editor.open_workout(workspace, activity_id, filename)
    if edit is None:
        raise HTTPException(404)
    edit_url = url_for(request, "edit_activity", activity_id=activity_id, program=filename)
    if request.method == "GET":
        return _render_editor(request, form, edit, edit_url)
    if not compare_digest(form.get("version", "").encode(), edit.version.encode()):
        message = (
            "Тренировка или программа изменилась после открытия. Открой её заново."
            if edit.program
            else "Тренировка изменилась после открытия. Открой её заново."
        )
        return render_error(request, ConflictError(message), back_url=edit_url)
    return _save_edit(request, form, workspace, edit, edit_url)


def _save_edit(
    request: Request,
    form: Fields,
    workspace: Workspace,
    edit: editor.WorkoutEdit,
    edit_url: str,
) -> Response:
    local_errors: tuple[type[Exception], ...] = (OSError, *workspace.journal.errors)
    correction_errors: tuple[type[Exception], ...] = (StorageError, ValueError, *local_errors)
    reports: list[tuple[str, str]] = []

    def report(message: str, *, error: bool = False, recovery: Path | None = None) -> None:
        reports.append((message, "error" if error else "success"))
        if recovery:
            reports.append((f"В настройках выбери резервную копию «{recovery.name}» для восстановления.", "error"))

    try:
        corrected = edit.save(form, report)
    except editor.InvalidEdit as exc:
        return _render_editor(request, form, edit, edit_url, str(exc))
    except ApplicationError as exc:
        return render_error(request, exc, details=reports, back_url=edit_url)
    except local_errors:
        return render_error(request, StorageError(), details=reports, back_url=edit_url)
    request.session["saved_activity"] = edit.activity_id
    try:
        editor.remember_corrections(workspace, edit.before, corrected)
    except correction_errors:
        flash(request, "Не удалось запомнить замену для следующих тренировок.", "error")
    for message, category in reports:
        flash(request, message, category)
    return RedirectResponse(url_for(request, "index", week=week_start(edit.day)), 303)


def undo_edit(request: Request, form: Fields, journal: JournalDep, garmin: GarminDep) -> Response:
    paths = journal.backup_paths()
    if request.method == "POST":
        try:
            values = _RestoreForm.model_validate(
                {"backup": form.get("backup", ""), "confirm": form.get("confirm", "")}, strict=True
            )
        except ValidationError:
            raise InputError("Подтверди выбор резервной копии.") from None
        path = paths.get(values.backup)
        if path is None or not path.name.startswith(f"{values.confirm}-"):
            raise InputError("Подтверди выбор резервной копии.")
        try:
            restore(garmin.connect(), journal, path, confirmed_activity_id=values.confirm)
        except UpstreamError as exc:
            raise UpstreamError("Не удалось подтвердить восстановление. Проверь тренировку в Garmin.") from exc
        flash(request, "Garmin подтвердил восстановление тренировки.", "success")
        return RedirectResponse(url_for(request, "undo_edit"), 303)
    backups = journal.backup_summaries(paths)
    return render(request, "restore.html", backups=backups)
