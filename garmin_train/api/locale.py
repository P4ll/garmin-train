from collections.abc import Iterable

import click

from garmin_train.errors import ApplicationError
from garmin_train.i18n import language, terminal_text, tr


class _HelpFormatter(click.HelpFormatter):
    def write_usage(self, prog: str, args: str = "", prefix: str | None = None) -> None:
        args = args.replace("[OPTIONS]", tr("[OPTIONS]")).replace("COMMAND [ARGS]...", tr("COMMAND [ARGS]..."))
        super().write_usage(prog, args, prefix or tr("Usage: "))

    def write_heading(self, heading: str) -> None:
        super().write_heading(tr(heading))

    def write_text(self, text: str) -> None:
        super().write_text(tr(text))

    def write_dl(
        self, rows: Iterable[tuple[str, str]], col_max: int = 30, col_spacing: int = 2
    ) -> None:
        super().write_dl([(term, tr(description)) for term, description in rows], col_max, col_spacing)


class _Context(click.Context):
    formatter_class = _HelpFormatter


class LocalizedCommand(click.Command):
    context_class = _Context

    def get_short_help_str(self, limit: int = 45) -> str:
        return tr(self.short_help or self.help or "")


class LocalizedGroup(click.Group):
    context_class = _Context


def select_language(ctx: click.Context, _param: click.Parameter, value: str) -> None:
    if not ctx.resilient_parsing:
        language.set(value)


def show_application_error(error: ApplicationError) -> None:
    click.echo(tr("Error: {message}", message=terminal_text(error)), err=True)


def show_click_error(exc: click.ClickException) -> None:
    if language.get() == "en":
        exc.show()
        return

    if isinstance(exc, click.UsageError) and exc.ctx is not None:
        click.echo(exc.ctx.get_usage(), err=True)

    if isinstance(exc, click.BadParameter):
        param = exc.param
        hint = exc.param_hint or (param.get_error_hint(exc.ctx) if param is not None else "")
        if isinstance(hint, (list, tuple)):
            hint = " / ".join(hint)
        if isinstance(exc, click.MissingParameter):
            message = tr("Missing parameter {parameter}.", parameter=hint)
        elif param is not None and isinstance(param.type, click.Choice):
            message = tr(
                "Invalid value for {parameter}. Choose from: {choices}.",
                parameter=hint,
                choices=", ".join(map(str, param.type.choices)),
            )
        else:
            message = tr("Invalid value for {parameter}.", parameter=hint)
    elif isinstance(exc, click.NoSuchOption):
        message = tr("Unknown option {option}.", option=exc.option_name)
    elif isinstance(exc, click.BadOptionUsage):
        message = tr("Check the value for {option}.", option=exc.option_name)
    else:
        message = tr("Invalid command or arguments. See --help.")
    click.echo(tr("Error: {message}", message=message), err=True)
