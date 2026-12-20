from secrets import compare_digest
from threading import Lock
from typing import Annotated, cast

from fastapi import Depends, HTTPException, Request
from starlette.datastructures import ImmutableMultiDict

from garmin_train.models.preferences import Preferences
from garmin_train.services.ports import Journal, Schedule
from garmin_train.services.programs.programs import Library
from garmin_train.services.workspace import Assistant, GarminAccess, Settings, Workspace


class WebState:
    def __init__(self) -> None:
        self.pending: tuple[str, float, dict[str, object]] | None = None
        self.login_lock = Lock()
        self.chat_lock = Lock()
        self.sync_lock = Lock()


async def get_state(request: Request) -> WebState:
    return request.app.state.web


async def get_workspace(request: Request) -> Workspace:
    return request.app.state.workspace


StateDep = Annotated[WebState, Depends(get_state)]
WorkspaceDep = Annotated[Workspace, Depends(get_workspace)]


async def get_calendar(workspace: WorkspaceDep) -> Schedule:
    return workspace.calendar


async def get_journal(workspace: WorkspaceDep) -> Journal:
    return workspace.journal


async def get_library(workspace: WorkspaceDep) -> Library:
    return workspace.library


async def get_garmin(workspace: WorkspaceDep) -> GarminAccess:
    return workspace.garmin


async def get_settings(workspace: WorkspaceDep) -> Settings:
    return workspace.settings


async def get_assistant(workspace: WorkspaceDep) -> Assistant:
    return workspace.assistant


LibraryDep = Annotated[Library, Depends(get_library)]
GarminDep = Annotated[GarminAccess, Depends(get_garmin)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
AssistantDep = Annotated[Assistant, Depends(get_assistant)]


def get_preferences(settings: SettingsDep) -> Preferences:
    return settings.preferences()


async def checked_form(request: Request) -> ImmutableMultiDict[str, str]:
    if request.method != "POST":
        return ImmutableMultiDict()
    # No uploads: every form value is text, including repeated schedule fields.
    form = cast(ImmutableMultiDict[str, str], await request.form(max_files=0))
    if not compare_digest(form.get("csrf", "").encode(), request.app.state.csrf):
        raise HTTPException(403)
    return form


CalendarDep = Annotated[Schedule, Depends(get_calendar)]
JournalDep = Annotated[Journal, Depends(get_journal)]
PreferencesDep = Annotated[Preferences, Depends(get_preferences)]
Fields = Annotated[ImmutableMultiDict[str, str], Depends(checked_form)]


async def display_preferences(request: Request, preferences: PreferencesDep) -> None:
    request.state.preferences = preferences
