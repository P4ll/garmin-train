import sys
from typing import Literal

from garmin_train.application.catalog import ExerciseCatalog, ExerciseCode
from garmin_train.application.drafts import RecordedDraft
from garmin_train.application.edits import save_recorded_edits
from garmin_train.application.ports import Garmin, Journal
from garmin_train.cli.constants import CATALOG_PAGE_SIZE
from garmin_train.cli.editor_input import latest_activity_id, report_save, set_selection
from garmin_train.i18n import language, terminal_text, tr


def _pick_exercise(target: str, query: str, catalog: ExerciseCatalog) -> ExerciseCode | None:
    matches = catalog.search(query)
    start = 0
    while True:
        end = min(start + CATALOG_PAGE_SIZE, len(matches))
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
    name_key = "name_ru" if language.get() == "ru" else "garmin_en"

    def show() -> None:
        print(
            tr(
                "Selected workout: {day} · {title} ({activity_id})",
                day=day,
                title=terminal_text(title),
                activity_id=activity_id,
            )
        )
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

    show()
    while True:
        command = input("> ").strip()
        if command == "q":
            return
        if command == "save":
            if not save_recorded_edits(
                repository, journal, activity_id, workout, draft.rows, prior, report=report_save
            ):
                print(tr("No changes to save."))
            return
        if command in ("", "show"):
            show()
            continue
        fields = command.split()
        measure = fields[0] == "measure"
        try:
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
            show()
        except (ValueError, ArithmeticError) as exc:
            print(tr("Error: {message}", message=terminal_text(exc)), file=sys.stderr)
