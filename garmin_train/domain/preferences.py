from typing import TypedDict


class Preferences(TypedDict, total=False):
    auto: bool
    pounds: bool
    theme: str


class SyncStatus(TypedDict, total=False):
    attempt: float
    error: str
    success: str
    period: str
