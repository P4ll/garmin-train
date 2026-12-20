from dataclasses import dataclass, field

from garmin_train.errors import ApplicationError


@dataclass
class SyncReport:
    total: int = 0
    with_sets: int = 0
    no_sets: int = 0
    failures: dict[int, ApplicationError] = field(default_factory=dict)
    search_error: ApplicationError | None = None


@dataclass(frozen=True)
class SyncResult:
    total: int = 0
    error: ApplicationError | None = None
