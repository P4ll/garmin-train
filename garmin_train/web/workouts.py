from secrets import compare_digest

from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask.typing import ResponseReturnValue

from garmin_train.application import editor, rename
from garmin_train.application.catalog import suggestions
from garmin_train.application.edits import save_recorded_edits, save_update
from garmin_train.application.plan import week_start
from garmin_train.application.restore import restore
from garmin_train.application.workspace import Workspace
from garmin_train.web.common import require_activity


def register(app: Flask, workspace: Workspace) -> None:
    journal, access = workspace.journal, workspace.garmin
    local_errors: tuple[type[Exception], ...] = (ValueError, OSError, *journal.errors)
    save_errors = local_errors + access.errors

    @app.get("/exercises/search")
    def search_exercises() -> dict[str, object]:
        query = request.args.get("q", "").strip()
        return suggestions(journal, query, limit=12)

    @app.post("/workouts/<int:activity_id>/rename")
    def rename_workout(activity_id: int) -> ResponseReturnValue:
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
                workspace, activity_id, name, target, request.form.get("original"), request.form.get("version")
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

    @app.route("/workouts/<int:activity_id>/edit", methods=["GET", "POST"])
    def edit_activity(activity_id: int) -> ResponseReturnValue:
        require_activity(activity_id)
        prior = journal.read(activity_id)
        if prior is None:
            abort(404)
        templates = workspace.library.templates()
        filename = request.args.get("program")
        if filename and filename not in templates:
            raise ValueError("Выбери программу из папки programs/.")
        repository = access.connect()
        try:
            workout = repository.read_activity(activity_id)
        except access.errors:
            return render_template("error.html", message="Не удалось прочитать подходы из Garmin."), 502
        title, day, before = workout
        title = prior.get("program") or title
        program = editor.preview_program(workspace, templates[filename], before) if filename else None
        edit_url = url_for("edit_activity", activity_id=activity_id, program=filename)
        version = editor.editor_version(before, prior, program)
        if request.method == "POST" and not compare_digest(
            request.form.get("version", "").encode(), version.encode()
        ):
            message = (
                "Тренировка или программа изменилась после открытия. Открой её заново."
                if program
                else "Тренировка изменилась после открытия. Открой её заново."
            )
            return render_template("error.html", message=message, back_url=edit_url), 409
        catalog = journal.catalog()
        rows = before["sets"]["exerciseSets"]
        fields = editor.working_fields(rows, catalog, program)
        calendar_url = url_for("index", week=week_start(day))

        def render_editor(message: str | None = None) -> tuple[str, int]:
            review = editor.review_context(workspace, prior, rows, fields, program, templates)
            return render_template(
                "edit_workout.html",
                title=title,
                day=day,
                version=version,
                form=request.form,
                calendar_url=calendar_url,
                message=message,
                edit_url=edit_url,
                templates=templates,
                program=program,
                **review,
            ), 400 if message else 200

        if request.method == "GET":
            return render_editor()
        try:
            edited = editor.edited_sets(workspace, rows, fields, request.form, program=program)
            if program:
                after, names = editor.submit_program(before, edited, program, request.form)
        except ValueError as exc:
            return render_editor(str(exc))

        reports: list[tuple[str, str]] = []

        def report(message: str, *, error: bool = False) -> None:
            reports.append((message, "error" if error else "success"))

        try:
            if program:
                save_update(
                    repository,
                    journal,
                    activity_id,
                    before,
                    after,
                    day=day,
                    program=program.name,
                    names=names,
                    prior=prior,
                    report=report,
                )
                corrected = after
            else:
                edited_payload = before["sets"].copy()
                edited_payload["exerciseSets"] = edited
                corrected = {"sets": edited_payload, "description": before["description"]}
                if not save_recorded_edits(
                    repository, journal, activity_id, workout, edited, prior, report=report
                ):
                    report("Изменений нет.")
        except save_errors as exc:
            message = "Не удалось сохранить правки в Garmin." if isinstance(exc, access.errors) else str(exc)
            return render_template("error.html", message=message, details=reports, back_url=edit_url), 502
        session["saved_activity"] = activity_id
        try:
            editor.remember_corrections(workspace, before, corrected)
        except local_errors:
            flash("Не удалось запомнить замену для следующих тренировок.", "error")
        for message, category in reports:
            flash(message, category)
        return redirect(calendar_url, 303)

    @app.route("/restore", methods=["GET", "POST"])
    def undo_edit() -> ResponseReturnValue:
        paths = journal.backup_paths()
        if request.method == "POST":
            path = paths.get(request.form.get("backup", ""))
            ident = request.form.get("confirm", type=int)
            if not path or not ident or not path.name.startswith(f"{ident}-"):
                raise ValueError("Подтверди выбор резервной копии.")
            try:
                restore(access.connect(), journal, path, confirmed_activity_id=ident)
            except access.errors:
                raise ValueError(
                    "Не удалось подтвердить восстановление. Проверь тренировку в Garmin."
                ) from None
            flash("Garmin подтвердил восстановление тренировки.", "success")
            return redirect(url_for("undo_edit"), 303)
        backups = journal.backup_summaries(paths)
        return render_template("restore.html", backups=backups)
