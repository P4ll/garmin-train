from secrets import compare_digest

from fastapi import HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from garmin_train.actions import editor, rename
from garmin_train.actions.catalog import suggestions
from garmin_train.actions.plan import week_start
from garmin_train.actions.restore import restore
from garmin_train.actions.workspace import Workspace
from garmin_train.handlers.web.common import (
    flash,
    render,
    require_activity,
    url_for,
)
from garmin_train.handlers.web.dependencies import Fields, JournalDep, WorkspaceDep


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


def rename_workout(request: Request, form: Fields, workspace: WorkspaceDep, activity_id: int) -> Response:
    require_activity(activity_id)
    back_url = url_for(request, "workout_detail", activity_id=activity_id)

    def error(message: str, status: int) -> Response:
        return render(request, "error.html", status, message=message, back_url=back_url)

    name = form.get("name", "").strip()
    target = form.get("target")
    if not name or len(name) > 160 or not name.isprintable():
        return error("Укажи название тренировки одной строкой, до 160 символов.", 400)
    if target not in ("journal", "garmin", "confirm"):
        return error("Выбери, где изменить название тренировки.", 400)

    try:
        result = rename.rename_workout(
            workspace, activity_id, name, target, form.get("original"), form.get("version")
        )
    except rename.RenameConflict as exc:
        return error(str(exc), 409)
    except rename.RenameFailed as exc:
        return error(str(exc), 502)
    except rename.JournalUpdateFailed as exc:
        return error(str(exc), 503)
    if result is None:
        raise HTTPException(404)
    if isinstance(result, rename.RenamePreview):
        return render(
            request, "rename_workout.html", log=result.log, current=result.current, name=name,
            version=result.version, back_url=back_url,
        )
    flash(request, "Название подтверждено в Garmin и журнале." if result else "Название сохранено в журнале.", "success")
    return RedirectResponse(back_url, 303)


def edit_activity(request: Request, form: Fields, workspace: WorkspaceDep, activity_id: int) -> Response:
    require_activity(activity_id)
    filename = request.query_params.get("program")
    try:
        edit = editor.open_workout(workspace, activity_id, filename)
    except workspace.garmin.errors:
        return render(request, "error.html", 502, message="Не удалось прочитать подходы из Garmin.")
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
        return render(request, "error.html", 409, message=message, back_url=edit_url)
    return _save_edit(request, form, workspace, edit, edit_url)


def _save_edit(
    request: Request,
    form: Fields,
    workspace: Workspace,
    edit: editor.WorkoutEdit,
    edit_url: str,
) -> Response:
    local_errors: tuple[type[Exception], ...] = (ValueError, OSError, *workspace.journal.errors)
    reports: list[tuple[str, str]] = []

    def report(message: str, *, error: bool = False) -> None:
        reports.append((message, "error" if error else "success"))

    try:
        corrected = edit.save(form, report)
    except editor.InvalidEdit as exc:
        return _render_editor(request, form, edit, edit_url, str(exc))
    except (*local_errors, *workspace.garmin.errors) as exc:
        message = "Не удалось сохранить правки в Garmin." if isinstance(exc, workspace.garmin.errors) else str(exc)
        return render(request, "error.html", 502, message=message, details=reports, back_url=edit_url)
    request.session["saved_activity"] = edit.activity_id
    try:
        editor.remember_corrections(workspace, edit.before, corrected)
    except local_errors:
        flash(request, "Не удалось запомнить замену для следующих тренировок.", "error")
    for message, category in reports:
        flash(request, message, category)
    return RedirectResponse(url_for(request, "index", week=week_start(edit.day)), 303)


def undo_edit(request: Request, form: Fields, workspace: WorkspaceDep) -> Response:
    paths = workspace.journal.backup_paths()
    if request.method == "POST":
        path = paths.get(form.get("backup", ""))
        try:
            ident = int(form.get("confirm", ""))
        except ValueError:
            ident = 0
        if not path or not ident or not path.name.startswith(f"{ident}-"):
            raise ValueError("Подтверди выбор резервной копии.")
        try:
            restore(workspace.garmin.connect(), workspace.journal, path, confirmed_activity_id=ident)
        except workspace.garmin.errors:
            raise ValueError(
                "Не удалось подтвердить восстановление. Проверь тренировку в Garmin."
            ) from None
        flash(request, "Garmin подтвердил восстановление тренировки.", "success")
        return RedirectResponse(url_for(request, "undo_edit"), 303)
    backups = workspace.journal.backup_summaries(paths)
    return render(request, "restore.html", backups=backups)
