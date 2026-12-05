import logging
import os
import sys
from pathlib import Path

import click

from garmin_train import handlers
from garmin_train.cli_locale import LocalizedGroup, select_language, show_click_error
from garmin_train.i18n import language, tr
from garmin_train.repositories.garmin import GARMIN_ERRORS


@click.group(
    cls=LocalizedGroup,
    commands=[
        handlers.list_activities, handlers.list_programs, handlers.apply_program,
        handlers.review_latest, handlers.search_catalog, handlers.review_activity,
        handlers.restore_activity, handlers.export_workouts,
    ],
    context_settings={"help_option_names": ["-h", "--help"]},
)
@click.option("--lang", type=click.Choice(["en", "ru"]), default="en", is_eager=True, expose_value=False,
              callback=select_language, help="Interface language (default: en).")
@click.pass_context
def cli(ctx):
    """Edit and export strength workouts from Garmin Connect."""
    default_home = Path(__file__).resolve().with_name("creds")
    ctx.obj = Path(os.environ.get("GARMIN_TRAIN_HOME", default_home)).expanduser()
    logging.getLogger("garminconnect").setLevel(logging.CRITICAL)


def main(argv=None):
    active_language = language.set("en")
    try:
        return cli.main(args=argv, standalone_mode=False) or 0
    except click.ClickException as exc:
        show_click_error(exc)
        return exc.exit_code
    except click.Abort:
        click.echo(tr("Command interrupted."), err=True)
    except (ValueError, OSError, KeyError, *GARMIN_ERRORS) as exc:
        click.echo(tr("Error: {message}", message=exc), err=True)
    finally:
        language.reset(active_language)
    return 1


if __name__ == "__main__":
    sys.exit(main())
