from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from garmin_train.actions.export import CsvRow
from garmin_train.actions.ports import Garmin, Journal, Schedule, WatchUploads
from garmin_train.domain.coach import GymBlock
from garmin_train.domain.preferences import Preferences, SyncStatus
from garmin_train.domain.programs import Exercise
from garmin_train.domain.workout import WorkoutLog
from garmin_train.errors import AuthenticationError, UpstreamError

type Program = tuple[str, list[Exercise]]
type Message = tuple[str, str]


@dataclass(frozen=True)
class GarminAccess:
    errors: tuple[type[Exception], ...]
    expired: type[Exception]
    connected: Callable[[], bool]
    resume: Callable[[], Garmin | None]
    sign_in: Callable[[str, str, Callable[[], str]], tuple[Garmin, bool]]
    begin_login: Callable[[str, str], dict[str, object] | None]
    finish_login: Callable[[dict[str, object], str], None]
    uploads: WatchUploads
    watch_program: Callable[[str, Iterable[GymBlock]], dict[str, object]]

    def connect(self) -> Garmin:
        try:
            repository = self.resume()
        except self.expired:
            repository = None
        except AuthenticationError:
            repository = None
        except self.errors as exc:
            raise UpstreamError("Could not connect to Garmin. Check your connection and try again.") from exc
        if repository is None:
            raise AuthenticationError("Sign in to Garmin in Settings.")
        return repository


class ProgramReference(Protocol):
    def __call__(self, reference: str, *, from_config: bool = False) -> str: ...


@dataclass(frozen=True)
class Library:
    reference: ProgramReference
    list_programs: Callable[[], Iterator[str | Path]]
    builtins: Callable[[], dict[str, Path]]
    personal: Callable[[], dict[str, Path]]
    source: Callable[[str], str | Program]
    load: Callable[[str], Program]
    versioned: Callable[[Path], tuple[str, list[Exercise], str]]
    parse: Callable[[Mapping[str, object]], Program]
    save: Callable[[str | None, str | None, str, list[Exercise]], str | None]
    convert: Callable[[Path, Path], None]

    def templates(self) -> dict[str, Path]:
        return self.builtins() | self.personal()


@dataclass(frozen=True)
class Settings:
    preferences: Callable[[], Preferences]
    save_preferences: Callable[[Preferences], None]
    sync_status: Callable[[], SyncStatus]
    save_sync_status: Callable[[SyncStatus], None]
    clear_sync_status: Callable[[], None]
    database_backup: Callable[[], AbstractContextManager[Path]]


@dataclass(frozen=True)
class Assistant:
    connected: Callable[[], bool]
    login: Callable[[], None]
    explain: Callable[[str], str]
    conversations: Callable[[], list[tuple[str, str, str]]]
    messages: Callable[[str], list[Message]]
    reply: Callable[[tuple[Message, ...], str, Callable[[str], dict[str, object]]], str]
    save_turn: Callable[[str, str, str], None]


@dataclass(frozen=True)
class Workspace:
    calendar: Schedule
    journal: Journal
    library: Library
    garmin: GarminAccess
    settings: Settings
    assistant: Assistant
    write_csv: Callable[[Path, Iterable[CsvRow]], None]
    editor_history: Callable[[WorkoutLog, str, bool], tuple[WorkoutLog | None, dict[str, str]]]
    save_corrections: Callable[[Iterable[tuple[str, str]]], None]
