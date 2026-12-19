from hashlib import sha256
from json import dumps
from pathlib import Path
from secrets import compare_digest
from sqlite3 import Error as SQLiteError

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

from garmin_train.application.edits import save_recorded_edits, save_update
from garmin_train.application.restore import restore
from garmin_train.domain.activity import ActivitySets, apply_program, valid_activity_id
from garmin_train.domain.catalog import catalog_rows, normalize
from garmin_train.domain.plan import week_start
from garmin_train.repositories import files
from garmin_train.repositories.constants.garmin import GARMIN_ERRORS
from garmin_train.repositories.journal import Journal
from garmin_train.repositories.programs import user_programs
from garmin_train.web import editor
from garmin_train.web.common import connect_garmin


def register(app: Flask, root: Path, journal: Journal) -> None:
    @app.get("/exercises/search")
    def search_exercises() -> dict[str, object]:
        query = request.args.get("q", "").strip()
        if len(query) > 200 or not normalize(query):
            return {"matches": [], "more": False}
        catalog = journal.catalog()
        rows = catalog_rows(query, None, "relevance", journal.read_aliases(), catalog)
        limit = 12
        return {
            "matches": [
                {"name": name, "code": code, "aliases": aliases, "value": editor.exercise_option(code, catalog)}
                for code, name, *_, aliases in rows[:limit]
            ],
            "more": len(rows) > limit,
        }

    @app.post("/workouts/<int:activity_id>/rename")
    def rename_workout(activity_id: int) -> ResponseReturnValue:
        if not valid_activity_id(activity_id):
            abort(404)
        back_url = url_for("workout_detail", activity_id=activity_id)

        def error(message: str, status: int) -> tuple[str, int]:
            return render_template("error.html", message=message, back_url=back_url), status

        name = request.form.get("name", "").strip()
        target = request.form.get("target")
        if not name or len(name) > 160 or not name.isprintable():
            return error("Укажи название тренировки одной строкой, до 160 символов.", 400)
        if target not in ("journal", "garmin", "confirm"):
            return error("Выбери, где изменить название тренировки.", 400)

        with journal.lock(activity_id):
            log = journal.read(activity_id)
            if log is None:
                abort(404)
            original = log.get("program", "")
            if original != request.form.get("original"):
                return error("Название в журнале уже изменилось. Открой тренировку заново.", 409)
            remote = target != "journal"
            if remote:
                try:
                    garmin = connect_garmin(root)
                    current = garmin.activity_name(activity_id)
                except GARMIN_ERRORS:
                    return error("Не удалось прочитать название в Garmin. Журнал не изменён.", 502)
                version = sha256(dumps([activity_id, original, current, name]).encode()).hexdigest()
                if target == "garmin":
                    return render_template(
                        "rename_workout.html", log=log, current=current, name=name, version=version, back_url=back_url,
                    )
                if version != request.form.get("version"):
                    return error("Название изменилось после предпросмотра. Проверь тренировку заново.", 409)
                if current != name:
                    try:
                        garmin.save_activity_name(activity_id, name)
                        confirmed = garmin.activity_name(activity_id) == name
                    except (*GARMIN_ERRORS, ValueError):
                        confirmed = False
                    if not confirmed:
                        return error("Запись не подтверждена. Журнал не изменён. Проверь название в Garmin.", 502)
            if original != name:
                try:
                    journal.rename(activity_id, name, from_garmin=remote)
                except (OSError, SQLiteError):
                    if remote:
                        return error("Название в Garmin подтверждено, но журнал не обновлён. Повтори локально.", 503)
                    raise

        flash("Название подтверждено в Garmin и журнале." if remote else "Название сохранено в журнале.", "success")
        return redirect(back_url, 303)

    @app.route("/workouts/<int:activity_id>/edit", methods=["GET", "POST"])
    def edit_activity(activity_id: int) -> ResponseReturnValue:
        if not valid_activity_id(activity_id):
            abort(404)
        prior = journal.read(activity_id)
        if prior is None:
            abort(404)
        templates = files.program_template_paths() | user_programs(root)
        filename = request.args.get("program")
        if filename and filename not in templates:
            raise ValueError("Выбери программу из папки programs/.")
        repository = connect_garmin(root)
        try:
            workout = repository.read_activity(activity_id)
        except GARMIN_ERRORS:
            return render_template("error.html", message="Не удалось прочитать подходы из Garmin."), 502
        title, day, before = workout
        title = prior.get("program") or title
        program = editor.preview_program(root, templates[filename], before) if filename else None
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
            review = editor.review_context(root, prior, rows, fields, program, templates)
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
            edited = editor.edited_sets(root, rows, fields, request.form, program=program)
            if program:
                assignments = editor.submitted_assignments(program, request.form)
                after, names = apply_program(before, edited, assignments, program.exercises)
        except ValueError as exc:
            return render_editor(str(exc))

        reports: list[tuple[str, str]] = []

        def report(message: str, *, error: bool = False) -> None:
            reports.append((message, "error" if error else "success"))

        corrected: ActivitySets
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
                corrected = {"sets": edited_payload}
                if not save_recorded_edits(
                    repository, journal, activity_id, workout, edited, prior, report=report
                ):
                    report("Изменений нет.")
        except (ValueError, OSError, SQLiteError, *GARMIN_ERRORS) as exc:
            message = "Не удалось сохранить правки в Garmin." if isinstance(exc, GARMIN_ERRORS) else str(exc)
            return render_template("error.html", message=message, details=reports, back_url=edit_url), 502
        session["saved_activity"] = activity_id
        try:
            editor.remember_corrections(root, before, corrected)
        except (OSError, ValueError, SQLiteError):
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
                restore(connect_garmin(root), journal, path, confirmed_activity_id=ident)
            except GARMIN_ERRORS:
                raise ValueError(
                    "Не удалось подтвердить восстановление. Проверь тренировку в Garmin."
                ) from None
            flash("Garmin подтвердил восстановление тренировки.", "success")
            return redirect(url_for("undo_edit"), 303)
        backups = journal.backup_summaries(paths)
        return render_template("restore.html", backups=backups)
