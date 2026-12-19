import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path

import click

from garmin_train.api.cli import COMMANDS
from garmin_train.api.locale import LocalizedGroup, select_language, show_click_error
from garmin_train.bootstrap import SERVICE_ERRORS, build_workspace
from garmin_train.i18n import language, terminal_text, tr


@click.group(
    cls=LocalizedGroup,
    commands=COMMANDS,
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
    ctx.obj = build_workspace(Path(os.environ.get("GARMIN_TRAIN_HOME", default_home)).expanduser())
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
    except (ValueError, OSError, KeyError, *SERVICE_ERRORS) as exc:
        click.echo(tr("Error: {message}", message=terminal_text(exc)), err=True)
    finally:
        language.reset(active_language)
    return 1


if __name__ == "__main__":
    sys.exit(main())
