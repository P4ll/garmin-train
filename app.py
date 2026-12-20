import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path

import click

from garmin_train.api.cli import COMMANDS
from garmin_train.api.locale import (
    LocalizedGroup,
    select_language,
    show_application_error,
    show_click_error,
)
from garmin_train.bootstrap import SERVICE_ERRORS, build_workspace
from garmin_train.errors import ApplicationError, InputError, StorageError
from garmin_train.i18n import language, tr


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
    except ApplicationError as exc:
        show_application_error(exc)
    except ValueError:
        show_application_error(InputError())
    except OSError:
        show_application_error(StorageError())
    except (KeyError, *SERVICE_ERRORS):
        show_application_error(ApplicationError())
    finally:
        language.reset(active_language)
    return 1


if __name__ == "__main__":
    sys.exit(main())
