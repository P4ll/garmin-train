from typing import Annotated, TypedDict

from pydantic import ConfigDict, Field, FiniteFloat, with_config


@with_config(ConfigDict(extra="forbid"))
class Preferences(TypedDict, total=False):
    auto: bool
    pounds: bool
    theme: Annotated[str, Field(pattern=r"^(auto|light|dark)$")]


@with_config(ConfigDict(extra="forbid"))
class SyncStatus(TypedDict, total=False):
    attempt: FiniteFloat
    error: str
    success: str
    period: str
