from garmin_train.i18n import tr


class ApplicationError(Exception):
    """An expected failure with a message safe to show to the user."""

    default_message = "The operation could not be completed."

    def __init__(self, message: str | None = None, /, **values: object) -> None:
        super().__init__(message if message is not None else self.default_message)
        self.values = values

    def __str__(self) -> str:
        message = tr(super().__str__())
        return message.format(**self.values) if self.values else message


class InputError(ApplicationError, ValueError):
    default_message = "Check the values you entered."


class ConflictError(ApplicationError):
    default_message = "The data changed. Open it again and retry."


class AuthenticationError(ApplicationError):
    default_message = "Sign in again to continue."


class UpstreamError(ApplicationError):
    default_message = "The online service could not complete the request. Try again later."


class StorageError(ApplicationError):
    default_message = "Could not access local data. Check that it is available and try again."
