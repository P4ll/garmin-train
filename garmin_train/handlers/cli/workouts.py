import csv
import sys
from collections.abc import Iterable, Iterator
from datetime import date
from getpass import getpass
from itertools import groupby, zip_longest
from pathlib import Path
from shutil import get_terminal_size
from textwrap import wrap
from typing import Literal

import click

from garmin_train.errors import AuthenticationError, InputError
from garmin_train.handlers.cli import edit, review
from garmin_train.i18n import terminal_text, tr
from garmin_train.models.exercise import CatalogRow
from garmin_train.services.export import export
from garmin_train.services.ports import Garmin
from garmin_train.services.programs.catalog import search_catalog as catalog_search
from garmin_train.services.sync import sync
from garmin_train.services.training.history import exercise_progress
from garmin_train.services.workspace import Workspace


def _connect(workspace: Workspace) -> Garmin:
    garmin = workspace.garmin
    try:
        repository = garmin.resume()
        if repository is not None:
            return repository
    except (AuthenticationError, garmin.expired):
        click.echo(tr("The Garmin session expired. Sign in again."), err=True)
    if not sys.stdin.isatty():
        raise AuthenticationError("Run this command in a terminal to sign in to Garmin.")
    repository, has_token = garmin.sign_in(
        input(tr("Garmin email: ")).strip(),
        getpass(tr("Garmin password: ")),
        lambda: input(tr("Garmin code: ")).strip(),
    )
    if not has_token:
        click.echo(tr("Garmin returned a temporary session without a token to save."), err=True)
    return repository


def list_activities(workspace: Workspace) -> None:
    items = _connect(workspace).strength_activities(20)
    if not items:
        click.echo(tr("No strength workouts found."))
    for activity in items:
        fields = activity["activityId"], activity["startTimeLocal"], activity["activityName"]
        click.echo("\t".join(map(terminal_text, fields)))


def list_programs(workspace: Workspace) -> None:
    for name in workspace.library.list_programs():
        click.echo(terminal_text(name))


def convert_workout_program(workspace: Workspace, source: Path, destination: Path) -> None:
    workspace.library.convert(source, destination)
    click.echo(tr("Program: {path}", path=terminal_text(destination)))


def edit_activity(workspace: Workspace, activity: int | Literal["choose"] | None) -> None:
    edit.edit_workout(_connect(workspace), workspace.journal, activity)


def review_activity(workspace: Workspace, activity: int | None, program: str | None, preview: bool) -> None:
    try:
        source = workspace.library.source(program) if program is not None else None
    except FileNotFoundError as exc:
        raise InputError("Program file {name!r} was not found.", name=Path(program or "").name) from exc
    review.review(_connect(workspace), workspace.journal, activity, source, preview)


def restore_activity(workspace: Workspace, backup: Path) -> None:
    review.restore(_connect(workspace), workspace.journal, backup)


def export_workouts(workspace: Workspace, start: date, end: date, csv_path: Path) -> None:
    count = export(workspace.journal, start, end, csv_path, workspace.write_csv)
    click.echo(tr("CSV: {path} (workouts: {count})", path=terminal_text(csv_path), count=count))


def sync_workouts(workspace: Workspace, start: date, end: date) -> int:
    if end < start:
        raise InputError("The end date is before the start date.")
    report = sync(workspace.journal, _connect(workspace), start, end)
    click.echo(
        tr(
            "Garmin sync: {total} processed, {sets} with working sets, {empty} without, {failed} failed.",
            total=report.total,
            sets=report.with_sets,
            empty=report.no_sets,
            failed=len(report.failures),
        )
    )
    if report.search_error:
        click.echo(terminal_text(report.search_error), err=True)
    for activity_id, error in report.failures.items():
        click.echo(f"{activity_id}: {terminal_text(error)}", err=True)
    return int(bool(report.search_error or report.failures))


def show_progress(workspace: Workspace, exercise: str, days: int) -> None:
    today = date.today()
    start = date.fromordinal(max(1, today.toordinal() - days + 1))
    results = exercise_progress(workspace.journal, exercise, start, today)
    if not results:
        raise InputError("No sets for this exercise in the selected period.")
    click.echo(tr("Date | Best set | Recorded volume (kg × reps)"))
    for item in results:
        best = f"{item.best[0]:g} kg × {item.best[1]}" if item.best else "—"
        volume = "—"
        if item.volume_kg is not None:
            volume = f"{item.volume_kg:g}"
            if item.partial_volume:
                volume += tr(" (partial)")
        click.echo(f"{item.day} | {best} | {volume}")
    click.echo(tr("Exercise labels from Garmin may be incorrect until reviewed."))


def search_catalog(workspace: Workspace, query: str, muscle: str | None, sort: str, tsv: bool) -> None:
    rows = catalog_search(workspace.journal, query, muscle, sort)
    if tsv:
        writer = csv.writer(sys.stdout, delimiter="\t", lineterminator="\n")
        writer.writerow(
            (
                tr("Garmin code"),
                tr("Name"),
                "Garmin (RU)",
                "Garmin (EN)",
                tr("Primary muscles"),
                tr("Secondary muscles"),
            )
        )
        writer.writerows(row[:-1] for row in rows)
    elif rows:
        _print_catalog_table(rows, sort == "muscle")
    else:
        click.echo(tr("No exercises found."))


def _catalog_lines(fields: Iterable[str], size: int) -> Iterator[str]:
    for field in fields:
        yield from wrap(terminal_text(field), width=size, break_on_hyphens=False)


def _print_catalog_row(row: CatalogRow, left: int, right: int) -> None:
    code, title, garmin_ru, garmin_en, primary, secondary, aliases = row
    exercise: tuple[str, ...] = (
        title,
        tr("Primary: {muscles}", muscles=primary),
        tr("Secondary: {muscles}", muscles=secondary),
    )
    if aliases:
        exercise += (tr("Also known as: {aliases}", aliases=aliases),)
    garmin = (code, f"RU: {garmin_ru}", f"EN: {garmin_en}")
    if right:
        for a, b in zip_longest(_catalog_lines(exercise, left), _catalog_lines(garmin, right), fillvalue=""):
            print(f"{a:<{left}} │ {b}".rstrip())
    else:
        for line in _catalog_lines((*exercise, *garmin), left):
            print(line)


def _print_catalog_table(rows: list[CatalogRow], grouped: bool) -> None:
    width = min(132, get_terminal_size(fallback=(100, 24)).columns)
    left = width * 2 // 5 if width >= 72 else width
    right = width - left - 3 if width >= 72 else 0
    separator = "─" * left + "─┼─" + "─" * right if right else "─" * width

    print(tr("Exercises: {count}", count=len(rows)))
    for group, items in groupby(rows, key=lambda row: row[4].partition(", ")[0] if grouped else ""):
        print()
        if group:
            for line in wrap(group if group != "—" else tr("Muscles not specified"), width=width):
                print(line)
        if right:
            print(f"{tr('Exercise'):<{left}} │ Garmin")
        print(separator)
        for row in items:
            _print_catalog_row(row, left, right)
            print(separator)
