from collections.abc import Iterable
from datetime import date

import click

from garmin_train.application import plan
from garmin_train.application.plan import Slot, week_start
from garmin_train.application.training import prescription
from garmin_train.application.workspace import Workspace
from garmin_train.cli.constants import WEEK_HELP
from garmin_train.cli.locale import LocalizedCommand, LocalizedGroup
from garmin_train.i18n import language, terminal_text, tr


@click.command("gui", cls=LocalizedCommand, help="Open the local browser interface for your training week.")
@click.option("--port", type=click.IntRange(min=1, max=65535), default=8765, show_default=True)
@click.option("--open-browser", is_flag=True, help="Launch the default browser after starting the server.")
@click.pass_obj
def open_gui(workspace: Workspace, port: int, open_browser: bool) -> None:
    from garmin_train.cli.gui import serve

    serve(workspace, port, open_browser=open_browser)


@click.group(
    "plan", cls=LocalizedGroup, invoke_without_command=True, help="View or change your weekly workout calendar."
)
@click.option("--week", type=date.fromisoformat, help=WEEK_HELP)
@click.pass_context
def workout_plan(ctx: click.Context, week: date | None) -> None:
    if ctx.invoked_subcommand is not None:
        return
    today = date.today()
    calendar = ctx.obj.calendar
    monday, confirmed, slots = plan.calendar_view(calendar, week, today)
    if not confirmed:
        _print_week(slots, today, proposed=True)
        click.echo(tr("Proposal only. Run plan set to confirm it."))
    else:
        _print_week(slots, today, suggested=plan.completion_suggestions(calendar, monday, ctx.obj.journal.catalog()))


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


@workout_plan.command(
    "set", cls=LocalizedCommand, help="Confirm the suggested week or assign your own dates and programs."
)
@click.argument("assignments", nargs=-1, metavar="[DATE=PROGRAM]...")
@click.option("--week", type=date.fromisoformat, help=WEEK_HELP)
@click.pass_context
def save_week(ctx: click.Context, assignments: tuple[str, ...], week: date | None) -> None:
    calendar = ctx.obj.calendar
    assert ctx.parent is not None
    group_week = ctx.parent.params["week"]
    if week is not None and group_week is not None and week_start(week) != week_start(group_week):
        raise ValueError(tr("The two --week options select different weeks."))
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
        raise ValueError(tr("Use unique assignments in YYYY-MM-DD=PROGRAM format.")) from exc
    today = date.today()
    if schedule:
        monday = week_start(week or min(schedule))
    else:
        monday, confirmed, slots = plan.calendar_view(calendar, week, today)
        if confirmed:
            raise ValueError(
                tr("This week is already confirmed. Use explicit date=program assignments to change it.")
            )
        schedule = {slot.day: slot.program for slot in slots}
    plan.save_week(calendar, monday, schedule)
    _print_week(calendar.week(monday), today)


@workout_plan.command(
    "link", cls=LocalizedCommand, help="Confirm which local Garmin workout completed a planned day."
)
@click.argument("day", type=date.fromisoformat)
@click.argument("activity", type=click.IntRange(min=1))
@click.pass_obj
def link_workout(workspace: Workspace, day: date, activity: int) -> None:
    plan.link_activity(workspace.calendar, day, activity)
    click.echo(tr("Linked {day} to Garmin workout {activity}.", day=day, activity=activity))


@click.command(
    "coach-login", cls=LocalizedCommand, help="Sign in with ChatGPT to enable optional coach explanations."
)
@click.pass_obj
def coach_login(workspace: Workspace) -> None:
    workspace.assistant.login()
    click.echo(tr("ChatGPT sign-in complete."))


@click.command("coach", cls=LocalizedCommand, help="Suggest sets, reps, and weight for your next workout.")
@click.option("--program", help="Override the calendar with a saved program name or .txt/.toml path.")
@click.option(
    "--step-kg",
    "increments",
    multiple=True,
    metavar="EXERCISE=KG",
    help="Available weight increment in kg, keyed by exercise number. Repeat for other exercises.",
)
@click.option(
    "--explain", is_flag=True, help="Send the proposed workout summary to ChatGPT for an explanation."
)
@click.pass_obj
def coach_workout(workspace: Workspace, program: str | None, increments: tuple[str, ...], explain: bool) -> None:
    today = date.today()
    calendar = workspace.calendar
    if program is None:
        slot = calendar.next_slot(today)
        if slot is None:
            raise ValueError(tr("No confirmed upcoming workout. Run plan or specify --program."))
        click.echo(tr("Planned workout: {day}", day=slot.day))
    else:
        slot = Slot(today, calendar.reference(program))
    workout = prescription(calendar, workspace.journal, slot, today, step_overrides=_weight_steps(increments))
    click.echo(terminal_text(workout.title))
    lines = []
    for number, exercise in enumerate(workout.recommendations, 1):
        reps = f"{exercise.rep_range[0]}–{exercise.rep_range[1]}" if exercise.rep_range else "—"
        if (targets := workout.targets(number - 1)) is not None:
            reps = " / ".join(str(n) if n is not None else reps for n, _ in targets)
            weight = " / ".join(f"{kg:g} kg" if kg is not None else "—" for _, kg in targets)
        else:
            weight = f"{exercise.weight_kg:g} kg" if exercise.weight_kg is not None else "—"
        line = tr(
            "{number}. {name} | sets: {sets} | reps: {reps} | weight: {weight} | {reason}",
            number=number,
            name=terminal_text(exercise.name),
            sets=exercise.sets,
            reps=reps,
            weight=weight,
            reason=terminal_text(exercise.reason),
        )
        click.echo(line)
        if explain:
            lines.append(line)
    if explain:
        click.echo(tr("ChatGPT explanation (local targets above are unchanged):"))
        summary = f"Language: {language.get()}\n" + "\n".join(lines)
        for line in workspace.assistant.explain(summary).splitlines():
            click.echo(terminal_text(line))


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
        raise ValueError(tr("Use one positive kg increment per exercise, e.g. --step-kg 2=2.5.")) from exc
