import sys
from typing import Literal

from garmin_train.handlers.cli.constants import CATALOG_PAGE_SIZE
from garmin_train.handlers.cli.editor_input import (
    latest_activity_id,
    report_save,
    set_selection,
)
from garmin_train.i18n import language, terminal_text, tr
from garmin_train.models.exercise import CatalogRow, ExerciseCode
from garmin_train.services.ports import Garmin, Journal
from garmin_train.services.programs.catalog import ExerciseCatalog
from garmin_train.services.programs.drafts import RecordedDraft
from garmin_train.services.workouts.edits import save_recorded_edits


def _show_catalog_page(target: str, matches: list[CatalogRow], start: int, end: int) -> None:
    print(
        tr(
            "Catalog for sets {target}: {first}–{last} of {total}",
            target=target,
            first=start + 1 if end else 0,
            last=end,
            total=len(matches),
        )
    )
    for index in range(start, end):
        code, name, _, _, _, _, matched_aliases = matches[index]
        suffix = f" — {terminal_text(matched_aliases)}" if matched_aliases else ""
        print(f"  {index + 1:>4}  {terminal_text(name)} ({terminal_text(code)}){suffix}")
    if not matches:
        print(tr("No exercises found."))
    print(tr("/SEARCH — filter, / — show all, n/p — next/previous, NUMBER — select, b — back."))


def _pick_exercise(target: str, query: str, catalog: ExerciseCatalog) -> ExerciseCode | None:
    matches = catalog.search(query)
    start = 0
    while True:
        end = min(start + CATALOG_PAGE_SIZE, len(matches))
        _show_catalog_page(target, matches, start, end)
        command = input("catalog> ").strip()
        if command == "b":
            return None
        if command.startswith("/"):
            matches = catalog.search(command[1:])
            start = 0
        elif command == "n":
            if end < len(matches):
                start = end
        elif command == "p":
            start = max(0, start - CATALOG_PAGE_SIZE)
        elif command.isdecimal() and len(command) <= len(str(end)) and start < (number := int(command)) <= end:
            return catalog.select(matches, number)
        else:
            print(tr("Choose an exercise number on this page."), file=sys.stderr)


def _measurement(value: float | None) -> str:
    return "—" if value is None else terminal_text(value)


def _choose_activity(repository: Garmin) -> int | None:
    activities = repository.strength_activities(20)
    if not activities:
        print(tr("No strength workouts found."))
        return None
    print(tr("Recent strength workouts:"))
    ids = {}
    for number, activity in enumerate(activities, 1):
        activity_id = int(activity["activityId"])
        ids[str(number)] = activity_id
        day = terminal_text(activity["startTimeLocal"][:10])
        title = terminal_text(activity["activityName"])
        print(f"  {number}. {day} · {title} ({activity_id})")
    while True:
        answer = input(tr("Enter a workout number or q to quit: ")).strip()
        if answer == "q":
            return None
        if answer in ids:
            return ids[answer]
        print(tr("Choose a workout number from the list."), file=sys.stderr)


def _show_workout(draft: RecordedDraft, heading: str, name_key: str) -> None:
    print(heading)
    print(f"{tr('Set'):>6}   {tr('Reps'):>5}  {tr('kg'):>7}  {tr('Exercise')}")
    for number, (changed, reps, weight, label) in enumerate(draft.preview(name_key), 1):
        marker = "*" if changed else " "
        print(
            f"{number:>6} {marker} {_measurement(reps):>5}  {_measurement(weight):>7}  "
            f"{terminal_text(label or tr('Unknown'))}"
        )
    print(
        tr(
            "SETS [SEARCH] — pick an exercise (e.g. 1-3 or 1, 3), measure SETS REPS [KG] — "
            "edit measurements (. keep, - clear)."
        )
    )
    print(tr("show — preview, save — write to Garmin, q — quit."))


def _apply_edit(draft: RecordedDraft, fields: list[str]) -> None:
    measure = fields[0] == "measure"
    if measure:
        fields = fields[1:]
        if len(fields) < 2:
            raise ValueError(tr("Enter measure SETS REPS [KG]."))
    target, selected, values = set_selection(fields, len(draft.active))
    if measure:
        if not 1 <= len(values) <= 2:
            raise ValueError(tr("Enter measure SETS REPS [KG]."))
        draft.measure(selected, values)
    elif (code := _pick_exercise(target, " ".join(values), draft.catalog)) is not None:
        draft.assign(selected, code)


def _edit_sets(draft: RecordedDraft, heading: str) -> bool:
    name_key = "name_ru" if language.get() == "ru" else "garmin_en"
    _show_workout(draft, heading, name_key)
    while True:
        command = input("> ").strip()
        if command == "q":
            return False
        if command == "save":
            return True
        if command in ("", "show"):
            _show_workout(draft, heading, name_key)
            continue
        try:
            _apply_edit(draft, command.split())
            _show_workout(draft, heading, name_key)
        except (ValueError, ArithmeticError) as exc:
            print(tr("Error: {message}", message=terminal_text(exc)), file=sys.stderr)


def edit_workout(
    repository: Garmin, journal: Journal, activity_id: int | Literal["choose"] | None
) -> None:
    if activity_id is None:
        activity_id = latest_activity_id(repository)
    elif activity_id == "choose":
        activity_id = _choose_activity(repository)
    if activity_id is None:
        return
    workout = repository.read_activity(activity_id)
    title, day, before = workout
    prior = journal.read(activity_id)
    draft = RecordedDraft(before, journal)
    heading = tr(
        "Selected workout: {day} · {title} ({activity_id})",
        day=day,
        title=terminal_text(title),
        activity_id=activity_id,
    )
    if not _edit_sets(draft, heading):
        return
    if not save_recorded_edits(repository, journal, activity_id, workout, draft.rows, prior, report=report_save):
        print(tr("No changes to save."))
