from collections.abc import Iterable
from datetime import date

import click

from garmin_train.errors import InputError
from garmin_train.i18n import language, terminal_text, tr
from garmin_train.models.calendar import Slot, week_start
from garmin_train.services.planning import calendar as planning
from garmin_train.services.training.training import Prescription, prescription
from garmin_train.services.workspace import Workspace


def workout_plan(ctx: click.Context, week: date | None) -> None:
    if ctx.invoked_subcommand is not None:
        return
    today = date.today()
    calendar = ctx.obj.calendar
    monday, confirmed, slots = planning.calendar_view(calendar, ctx.obj.library, week, today)
    if not confirmed:
        _print_week(slots, today, proposed=True)
        click.echo(tr("Proposal only. Run plan set to confirm it."))
    else:
        suggested = planning.completion_suggestions(calendar, ctx.obj.library, ctx.obj.journal, monday)
        _print_week(slots, today, suggested=suggested)


def _print_week(
    slots: Iterable[Slot], today: date, *, proposed: bool = False, suggested: dict[date, int] | None = None
) -> None:
    for slot in slots:
        if proposed:
            status = tr("proposed")
        elif slot.activity_id is not None:
            status = tr("completed (Garmin {activity_id})", activity_id=slot.activity_id)
        elif suggested and slot.day in suggested:
            status = tr(
                "possible match: Garmin {activity_id}; confirm with plan link", activity_id=suggested[slot.day]
            )
        else:
            status = tr("missed") if slot.day < today else tr("planned")
        click.echo(f"{slot.day} | {terminal_text(slot.program)} | {status}")


def save_week(ctx: click.Context, assignments: tuple[str, ...], week: date | None) -> None:
    calendar = ctx.obj.calendar
    assert ctx.parent is not None
    group_week = ctx.parent.params["week"]
    if week is not None and group_week is not None and week_start(week) != week_start(group_week):
        raise InputError("The two --week options select different weeks.")
    week = week or group_week
    try:
        schedule = {}
        for item in assignments:
            raw_day, program = item.split("=", 1)
            day = date.fromisoformat(raw_day)
            if not program or day in schedule:
                raise ValueError
            schedule[day] = program
    except ValueError as exc:
        raise InputError("Use unique assignments in YYYY-MM-DD=PROGRAM format.") from exc
    today = date.today()
    slots = planning.confirm_week(calendar, ctx.obj.library, schedule, week, today)
    _print_week(slots, today)


def link_workout(workspace: Workspace, day: date, activity: int) -> None:
    planning.link_activity(workspace.calendar, workspace.journal, day, activity)
    click.echo(tr("Linked {day} to Garmin workout {activity}.", day=day, activity=activity))


def coach_login(workspace: Workspace) -> None:
    workspace.assistant.login()
    click.echo(tr("ChatGPT sign-in complete."))


def coach_workout(workspace: Workspace, program: str | None, increments: tuple[str, ...], explain: bool) -> None:
    today = date.today()
    calendar = workspace.calendar
    if program is None:
        slot = calendar.next_slot(today)
        if slot is None:
            raise InputError("No confirmed upcoming workout. Run plan or specify --program.")
        click.echo(tr("Planned workout: {day}", day=slot.day))
    else:
        slot = Slot(today, workspace.library.reference(program))
    workout = prescription(workspace.library, workspace.journal, slot, today, step_overrides=_weight_steps(increments))
    click.echo(terminal_text(workout.title))
    lines: list[str] | None = [] if explain else None
    for line in _recommendation_lines(workout):
        click.echo(line)
        if lines is not None:
            lines.append(line)
    if lines is not None:
        click.echo(tr("ChatGPT explanation (local targets above are unchanged):"))
        summary = f"Language: {language.get()}\n" + "\n".join(lines)
        for line in workspace.assistant.explain(summary).splitlines():
            click.echo(terminal_text(line))


def _recommendation_lines(workout: Prescription) -> Iterable[str]:
    for number, exercise in enumerate(workout.recommendations, 1):
        reps = f"{exercise.rep_range[0]}–{exercise.rep_range[1]}" if exercise.rep_range else "—"
        if (targets := workout.targets(number - 1)) is not None:
            reps = " / ".join(str(n) if n is not None else reps for n, _ in targets)
            weight = " / ".join(f"{kg:g} kg" if kg is not None else "—" for _, kg in targets)
        else:
            weight = f"{exercise.weight_kg:g} kg" if exercise.weight_kg is not None else "—"
        yield tr(
            "{number}. {name} | sets: {sets} | reps: {reps} | weight: {weight} | {reason}",
            number=number,
            name=terminal_text(exercise.name),
            sets=exercise.sets,
            reps=reps,
            weight=weight,
            reason=terminal_text(exercise.reason),
        )


def _weight_steps(increments: Iterable[str]) -> dict[int, float]:
    try:
        steps = {}
        for item in increments:
            raw_number, raw_weight = item.split("=", 1)
            number, weight = int(raw_number), float(raw_weight)
            if number in steps:
                raise ValueError
            steps[number] = weight
        return steps
    except ValueError as exc:
        raise InputError("Use one positive kg increment per exercise, e.g. --step-kg 2=2.5.") from exc
