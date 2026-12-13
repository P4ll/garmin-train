import logging
import os
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

import click

from garmin_train.cli import handlers, training
from garmin_train.cli.locale import LocalizedGroup, select_language, show_click_error
from garmin_train.i18n import language, terminal_text, tr
from garmin_train.repositories.constants.garmin import GARMIN_ERRORS


@click.group(
    cls=LocalizedGroup,
    commands=[
        handlers.list_activities,
        handlers.list_programs,
        handlers.search_catalog,
        handlers.edit_activity,
        handlers.review_activity,
        handlers.restore_activity,
        handlers.export_workouts,
        handlers.show_progress,
        handlers.convert_workout_program,
        handlers.sync_workouts,
        training.workout_plan,
        training.coach_workout,
        training.coach_login,
        training.open_gui,
    ],
    context_settings={"help_option_names": ["-h", "--help"]},
)
@click.option(
    "--lang",
    type=click.Choice(["en", "ru"]),
    default="en",
    is_eager=True,
    expose_value=False,
    callback=select_language,
    help="Interface language (default: en).",
)
@click.pass_context
def cli(ctx: click.Context) -> None:
    """Edit and export strength workouts from Garmin Connect."""
    default_home = Path(__file__).resolve().with_name("creds")
    ctx.obj = Path(os.environ.get("GARMIN_TRAIN_HOME", default_home)).expanduser()
    logging.getLogger("garminconnect").setLevel(logging.CRITICAL)


def main(argv: Sequence[str] | None = None) -> int:
    active_language = language.set("en")
    try:
        return cli.main(args=argv, standalone_mode=False) or 0
    except click.ClickException as exc:
        show_click_error(exc)
        return exc.exit_code
    except click.Abort:
        click.echo(tr("Command interrupted."), err=True)
    except (ValueError, OSError, KeyError, sqlite3.Error, *GARMIN_ERRORS) as exc:
        click.echo(tr("Error: {message}", message=terminal_text(exc)), err=True)
    finally:
        language.reset(active_language)
    return 1


if __name__ == "__main__":
    sys.exit(main())
