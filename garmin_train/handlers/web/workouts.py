from secrets import compare_digest

from flask import (
    abort,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask.typing import ResponseReturnValue

from garmin_train.actions import editor, rename
from garmin_train.actions.catalog import suggestions
from garmin_train.actions.plan import week_start
from garmin_train.actions.restore import restore
from garmin_train.actions.workspace import Workspace
from garmin_train.handlers.web.common import require_activity


def _render_editor(edit: editor.WorkoutEdit, edit_url: str, message: str | None = None) -> tuple[str, int]:
    return render_template(
        "edit_workout.html",
        title=edit.prior.get("program") or edit.workout[0],
        day=edit.day,
        version=edit.version,
        form=request.form,
        calendar_url=url_for("index", week=week_start(edit.day)),
        message=message,
        edit_url=edit_url,
        templates=edit.templates,
        program=edit.program,
        **edit.review(),
    ), 400 if message else 200


class WorkoutViews:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self.journal = workspace.journal
        self.access = workspace.garmin
        self.local_errors: tuple[type[Exception], ...] = (ValueError, OSError, *self.journal.errors)
        self.save_errors = self.local_errors + self.access.errors

    def search_exercises(self) -> dict[str, object]:
        query = request.args.get("q", "").strip()
        return suggestions(self.journal, query, limit=12)

    def rename_workout(self, activity_id: int) -> ResponseReturnValue:
        require_activity(activity_id)
        back_url = url_for("workout_detail", activity_id=activity_id)

        def error(message: str, status: int) -> tuple[str, int]:
            return render_template("error.html", message=message, back_url=back_url), status

        name = request.form.get("name", "").strip()
        target = request.form.get("target")
        if not name or len(name) > 160 or not name.isprintable():
            return error("Укажи название тренировки одной строкой, до 160 символов.", 400)
        if target not in ("journal", "garmin", "confirm"):
            return error("Выбери, где изменить название тренировки.", 400)

        try:
            result = rename.rename_workout(
                self.workspace, activity_id, name, target, request.form.get("original"), request.form.get("version")
            )
        except rename.RenameConflict as exc:
            return error(str(exc), 409)
        except rename.RenameFailed as exc:
            return error(str(exc), 502)
        except rename.JournalUpdateFailed as exc:
            return error(str(exc), 503)
        if result is None:
            abort(404)
        if isinstance(result, rename.RenamePreview):
            return render_template(
                "rename_workout.html", log=result.log, current=result.current, name=name,
                version=result.version, back_url=back_url,
            )
        flash("Название подтверждено в Garmin и журнале." if result else "Название сохранено в журнале.", "success")
        return redirect(back_url, 303)

    def edit_activity(self, activity_id: int) -> ResponseReturnValue:
        require_activity(activity_id)
        filename = request.args.get("program")
        try:
            edit = editor.open_workout(self.workspace, activity_id, filename)
        except self.access.errors:
            return render_template("error.html", message="Не удалось прочитать подходы из Garmin."), 502
        if edit is None:
            abort(404)
        edit_url = url_for("edit_activity", activity_id=activity_id, program=filename)
        if request.method == "GET":
            return _render_editor(edit, edit_url)
        if not compare_digest(request.form.get("version", "").encode(), edit.version.encode()):
            message = (
                "Тренировка или программа изменилась после открытия. Открой её заново."
                if edit.program
                else "Тренировка изменилась после открытия. Открой её заново."
            )
            return render_template("error.html", message=message, back_url=edit_url), 409
        return self._save_edit(edit, edit_url)

    def _save_edit(self, edit: editor.WorkoutEdit, edit_url: str) -> ResponseReturnValue:
        reports: list[tuple[str, str]] = []

        def report(message: str, *, error: bool = False) -> None:
            reports.append((message, "error" if error else "success"))

        try:
            corrected = edit.save(request.form, report)
        except editor.InvalidEdit as exc:
            return _render_editor(edit, edit_url, str(exc))
        except self.save_errors as exc:
            message = "Не удалось сохранить правки в Garmin." if isinstance(exc, self.access.errors) else str(exc)
            return render_template("error.html", message=message, details=reports, back_url=edit_url), 502
        session["saved_activity"] = edit.activity_id
        try:
            editor.remember_corrections(self.workspace, edit.before, corrected)
        except self.local_errors:
            flash("Не удалось запомнить замену для следующих тренировок.", "error")
        for message, category in reports:
            flash(message, category)
        return redirect(url_for("index", week=week_start(edit.day)), 303)

    def undo_edit(self) -> ResponseReturnValue:
        paths = self.journal.backup_paths()
        if request.method == "POST":
            path = paths.get(request.form.get("backup", ""))
            ident = request.form.get("confirm", type=int)
            if not path or not ident or not path.name.startswith(f"{ident}-"):
                raise ValueError("Подтверди выбор резервной копии.")
            try:
                restore(self.access.connect(), self.journal, path, confirmed_activity_id=ident)
            except self.access.errors:
                raise ValueError(
                    "Не удалось подтвердить восстановление. Проверь тренировку в Garmin."
                ) from None
            flash("Garmin подтвердил восстановление тренировки.", "success")
            return redirect(url_for("undo_edit"), 303)
        backups = self.journal.backup_summaries(paths)
        return render_template("restore.html", backups=backups)
