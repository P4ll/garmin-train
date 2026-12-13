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

from garmin_train.application.export import export
from garmin_train.application.sync import sync
from garmin_train.cli import edit, review
from garmin_train.cli.locale import LocalizedCommand
from garmin_train.domain import progress
from garmin_train.domain.catalog import CatalogRow, catalog_rows
from garmin_train.i18n import terminal_text, tr
from garmin_train.repositories import files
from garmin_train.repositories.garmin import ExpiredSessionError, GarminRepository
from garmin_train.repositories.journal import Journal
from garmin_train.repositories.programs import convert_program, read_program_source


def _connect(root: Path) -> GarminRepository:
    try:
        repository = GarminRepository.resume(root)
        if repository is not None:
            return repository
    except ExpiredSessionError:
        click.echo(tr("The Garmin session expired. Sign in again."), err=True)
    if not sys.stdin.isatty():
        raise ValueError(tr("Run this command in a terminal to sign in to Garmin."))
    repository, has_token = GarminRepository.sign_in(
        root,
        input(tr("Garmin email: ")).strip(),
        getpass(tr("Garmin password: ")),
        prompt_mfa=lambda: input(tr("Garmin code: ")).strip(),
    )
    if not has_token:
        click.echo(tr("Garmin returned a temporary session without a token to save."), err=True)
    return repository


@click.command("activities", cls=LocalizedCommand, help="List recent strength workouts and their IDs.")
@click.pass_obj
def list_activities(root: Path) -> None:
    items = _connect(root).strength_activities(20)
    if not items:
        click.echo(tr("No strength workouts found."))
    for activity in items:
        fields = activity["activityId"], activity["startTimeLocal"], activity["activityName"]
        click.echo("\t".join(map(terminal_text, fields)))


@click.command("programs", cls=LocalizedCommand, help="List saved text programs.")
def list_programs() -> None:
    for name in files.list_programs():
        click.echo(terminal_text(name))


@click.command(
    "convert",
    cls=LocalizedCommand,
    help="Convert a program between .txt and .toml without connecting to Garmin.",
)
@click.argument("source", type=click.Path(dir_okay=False, path_type=Path))
@click.argument("destination", type=click.Path(dir_okay=False, path_type=Path))
@click.pass_obj
def convert_workout_program(root: Path, source: Path, destination: Path) -> None:
    convert_program(root, source, destination)
    click.echo(tr("Program: {path}", path=terminal_text(destination)))


def _activity_id(
    ctx: click.Context, param: click.Parameter, value: str | None
) -> int | Literal["choose"] | None:
    if value is None:
        return "choose"
    if value == "latest":
        return None
    # Click accepts strings at runtime; IntRange annotates the input as int.
    return click.IntRange(min=1).convert(value, param, ctx)  # type: ignore[arg-type]


@click.command("edit", cls=LocalizedCommand, help="Edit recorded sets with an interactive exercise catalog.")
@click.argument("activity", required=False, callback=_activity_id)
@click.pass_obj
def edit_activity(root: Path, activity: int | Literal["choose"] | None) -> None:
    edit.edit_workout(_connect(root), root, activity)


@click.command("review", cls=LocalizedCommand, help="Review a strength workout by ID or use 'latest'.")
@click.argument("activity", callback=_activity_id)
@click.option(
    "--program",
    help="Saved program name or .txt/.toml path. Omit to paste a program. TOML supports per-set reps and weight.",
)
@click.option("--preview", is_flag=True, help="Show the proposed changes without saving.")
@click.pass_obj
def review_activity(root: Path, activity: int | None, program: str | None, preview: bool) -> None:
    source = read_program_source(root, program) if program is not None else None
    review.review(_connect(root), root, activity, source, preview)


@click.command("restore", cls=LocalizedCommand, help="Restore a workout from a backup.")
@click.argument("backup", type=click.Path(path_type=Path))
@click.pass_obj
def restore_activity(root: Path, backup: Path) -> None:
    review.restore(_connect(root), root, backup)


@click.command(
    "export", cls=LocalizedCommand, help="Export confirmed workouts to CSV for an inclusive date range."
)
@click.argument("start", type=date.fromisoformat)
@click.argument("end", type=date.fromisoformat)
@click.argument("csv_path", metavar="CSV", type=click.Path(path_type=Path))
@click.pass_obj
def export_workouts(root: Path, start: date, end: date, csv_path: Path) -> None:
    count = export(files.workout_logs(root), start, end, csv_path, files.write_csv)
    click.echo(tr("CSV: {path} (workouts: {count})", path=terminal_text(csv_path), count=count))


@click.command(
    "sync", cls=LocalizedCommand, help="Import strength workouts for a date range without editing Garmin."
)
@click.argument("start", type=date.fromisoformat)
@click.argument("end", type=date.fromisoformat)
@click.pass_obj
def sync_workouts(root: Path, start: date, end: date) -> int:
    if end < start:
        raise ValueError(tr("The end date is before the start date."))
    report = sync(Journal(root), _connect(root), start, end)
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


@click.command("progress", cls=LocalizedCommand, help="Show results and training volume for one exercise.")
@click.argument("exercise")
@click.option(
    "--days",
    type=click.IntRange(min=1),
    default=90,
    show_default=True,
    help="Number of local calendar days to include, through today.",
)
@click.pass_obj
def show_progress(root: Path, exercise: str, days: int) -> None:
    today = date.today()
    start = date.fromordinal(max(1, today.toordinal() - days + 1))
    journal = Journal(root)
    catalog = journal.catalog()
    code = progress.resolve_exercise(exercise, catalog, journal.read_aliases)
    sessions = progress.exercise_sessions(
        files.workout_logs(root), exercise, catalog=catalog, start=start, end=today, code=code
    )
    if not sessions:
        raise ValueError(tr("No sets for this exercise in the selected period."))
    click.echo(tr("Date | Best set | Recorded volume (kg × reps)"))
    for item in progress.exercise_progress(sessions):
        best = f"{item.best[0]:g} kg × {item.best[1]}" if item.best else "—"
        volume = "—"
        if item.volume_kg is not None:
            volume = f"{item.volume_kg:g}"
            if item.partial_volume:
                volume += tr(" (partial)")
        click.echo(f"{item.day} | {best} | {volume}")
    click.echo(tr("Exercise labels from Garmin may be incorrect until reviewed."))


@click.command(
    "catalog", cls=LocalizedCommand, help="Browse Garmin exercises, search and sort by muscle group."
)
@click.argument("query", default="")
@click.option("--muscle", help="Filter by primary muscle name or code, such as LATS.")
@click.option(
    "--sort",
    type=click.Choice(["relevance", "name", "muscle"]),
    default="relevance",
    help="Sort by relevance (default), exercise name, or first primary muscle.",
)
@click.option("--tsv", is_flag=True, help="Print TSV rows instead of a table.")
@click.pass_obj
def search_catalog(root: Path, query: str, muscle: str | None, sort: str, tsv: bool) -> None:
    rows = catalog_rows(
        query, muscle, sort, files.read_aliases(root) if query else {}, files.exercise_catalog()
    )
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


def _print_catalog_table(rows: list[CatalogRow], grouped: bool) -> None:
    width = min(132, get_terminal_size(fallback=(100, 24)).columns)
    left = width * 2 // 5
    right = width - left - 3
    wide = width >= 72
    separator = "─" * left + "─┼─" + "─" * right if wide else "─" * width

    def lines(fields: Iterable[str], size: int) -> Iterator[str]:
        for field in fields:
            yield from wrap(terminal_text(field), width=size, break_on_hyphens=False)

    print(tr("Exercises: {count}", count=len(rows)))
    for group, items in groupby(rows, key=lambda row: row[4].partition(", ")[0] if grouped else ""):
        print()
        if group:
            for line in wrap(group if group != "—" else tr("Muscles not specified"), width=width):
                print(line)
        if wide:
            print(f"{tr('Exercise'):<{left}} │ Garmin")
        print(separator)
        for code, title, garmin_ru, garmin_en, primary, secondary, aliases in items:
            exercise: tuple[str, ...] = (
                title,
                tr("Primary: {muscles}", muscles=primary),
                tr("Secondary: {muscles}", muscles=secondary),
            )
            if aliases:
                exercise += (tr("Also known as: {aliases}", aliases=aliases),)
            garmin = (code, f"RU: {garmin_ru}", f"EN: {garmin_en}")
            if wide:
                for a, b in zip_longest(lines(exercise, left), lines(garmin, right), fillvalue=""):
                    print(f"{a:<{left}} │ {b}".rstrip())
            else:
                for line in lines((*exercise, *garmin), width):
                    print(line)
            print(separator)
