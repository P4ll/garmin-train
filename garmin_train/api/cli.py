from datetime import date
from pathlib import Path
from typing import Literal

import click

from garmin_train.api.locale import LocalizedCommand, LocalizedGroup
from garmin_train.handlers.cli import training, workouts
from garmin_train.services.workspace import Workspace

WEEK_HELP = "Any date in the week to display or change."


def _activity_id(
    ctx: click.Context, param: click.Parameter, value: str | None
) -> int | Literal["choose"] | None:
    if value is None:
        return "choose"
    if value == "latest":
        return None
    # Click accepts strings at runtime; IntRange annotates the input as int.
    return click.IntRange(min=1).convert(value, param, ctx)  # type: ignore[arg-type]


def _open_gui(workspace: Workspace, port: int, open_browser: bool) -> None:
    from garmin_train.api.gui import serve

    serve(workspace, port, open_browser=open_browser)


plan = LocalizedGroup(
    "plan",
    help="View or change your weekly workout calendar.",
    callback=click.pass_context(training.workout_plan),
    invoke_without_command=True,
    params=[click.Option(["--week"], type=date.fromisoformat, help=WEEK_HELP)],
    commands=[
        LocalizedCommand(
            "set",
            help="Confirm the suggested week or assign your own dates and programs.",
            callback=click.pass_context(training.save_week),
            params=[
                click.Argument(["assignments"], nargs=-1, metavar="[DATE=PROGRAM]..."),
                click.Option(["--week"], type=date.fromisoformat, help=WEEK_HELP),
            ],
        ),
        LocalizedCommand(
            "link",
            help="Confirm which local Garmin workout completed a planned day.",
            callback=click.pass_obj(training.link_workout),
            params=[
                click.Argument(["day"], type=date.fromisoformat),
                click.Argument(["activity"], type=click.IntRange(min=1)),
            ],
        ),
    ],
)

COMMANDS = [
    LocalizedCommand(
        "activities",
        help="List recent strength workouts and their IDs.",
        callback=click.pass_obj(workouts.list_activities),
    ),
    LocalizedCommand(
        "programs",
        help="List saved text programs.",
        callback=click.pass_obj(workouts.list_programs),
    ),
    LocalizedCommand(
        "catalog",
        help="Browse Garmin exercises, search and sort by muscle group.",
        callback=click.pass_obj(workouts.search_catalog),
        params=[
            click.Argument(["query"], default=""),
            click.Option(["--muscle"], help="Filter by primary muscle name or code, such as LATS."),
            click.Option(
                ["--sort"], type=click.Choice(["relevance", "name", "muscle"]), default="relevance",
                help="Sort by relevance (default), exercise name, or first primary muscle.",
            ),
            click.Option(["--tsv"], is_flag=True, help="Print TSV rows instead of a table."),
        ],
    ),
    LocalizedCommand(
        "edit",
        help="Edit recorded sets with an interactive exercise catalog.",
        callback=click.pass_obj(workouts.edit_activity),
        params=[click.Argument(["activity"], required=False, callback=_activity_id)],
    ),
    LocalizedCommand(
        "review",
        help="Review a strength workout by ID or use 'latest'.",
        callback=click.pass_obj(workouts.review_activity),
        params=[
            click.Argument(["activity"], callback=_activity_id),
            click.Option(
                ["--program"],
                help="Saved program name or .txt/.toml path. Omit to paste a program. TOML supports per-set reps and weight.",
            ),
            click.Option(["--preview"], is_flag=True, help="Show the proposed changes without saving."),
        ],
    ),
    LocalizedCommand(
        "restore",
        help="Restore a workout from a backup.",
        callback=click.pass_obj(workouts.restore_activity),
        params=[click.Argument(["backup"], type=click.Path(path_type=Path))],
    ),
    LocalizedCommand(
        "export",
        help="Export confirmed workouts to CSV for an inclusive date range.",
        callback=click.pass_obj(workouts.export_workouts),
        params=[
            click.Argument(["start"], type=date.fromisoformat),
            click.Argument(["end"], type=date.fromisoformat),
            click.Argument(["csv_path"], metavar="CSV", type=click.Path(dir_okay=False, path_type=Path)),
        ],
    ),
    LocalizedCommand(
        "progress",
        help="Show results and training volume for one exercise.",
        callback=click.pass_obj(workouts.show_progress),
        params=[
            click.Argument(["exercise"]),
            click.Option(
                ["--days"], type=click.IntRange(min=1), default=90, show_default=True,
                help="Number of local calendar days to include, through today.",
            ),
        ],
    ),
    LocalizedCommand(
        "convert",
        help="Convert a program between .txt and .toml without connecting to Garmin.",
        callback=click.pass_obj(workouts.convert_workout_program),
        params=[
            click.Argument(["source"], type=click.Path(dir_okay=False, path_type=Path)),
            click.Argument(["destination"], type=click.Path(dir_okay=False, path_type=Path)),
        ],
    ),
    LocalizedCommand(
        "sync",
        help="Import strength workouts for a date range without editing Garmin.",
        callback=click.pass_obj(workouts.sync_workouts),
        params=[
            click.Argument(["start"], type=date.fromisoformat),
            click.Argument(["end"], type=date.fromisoformat),
        ],
    ),
    plan,
    LocalizedCommand(
        "coach",
        help="Suggest sets, reps, and weight for your next workout.",
        callback=click.pass_obj(training.coach_workout),
        params=[
            click.Option(["--program"], help="Override the calendar with a saved program name or .txt/.toml path."),
            click.Option(
                ["--step-kg", "increments"], multiple=True, metavar="EXERCISE=KG",
                help="Available weight increment in kg, keyed by exercise number. Repeat for other exercises.",
            ),
            click.Option(
                ["--explain"], is_flag=True,
                help="Send the proposed workout summary to ChatGPT for an explanation.",
            ),
        ],
    ),
    LocalizedCommand(
        "coach-login",
        help="Sign in with ChatGPT to enable optional coach explanations.",
        callback=click.pass_obj(training.coach_login),
    ),
    LocalizedCommand(
        "gui",
        help="Open the local browser interface for your training week.",
        callback=click.pass_obj(_open_gui),
        params=[
            click.Option(["--port"], type=click.IntRange(min=1, max=65535), default=8765, show_default=True),
            click.Option(["--open-browser"], is_flag=True, help="Launch the default browser after starting the server."),
        ],
    ),
]
