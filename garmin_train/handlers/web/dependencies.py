from secrets import compare_digest
from threading import Lock
from typing import Annotated, cast

from fastapi import Depends, HTTPException, Request
from starlette.datastructures import ImmutableMultiDict

from garmin_train.actions.ports import Journal, Schedule
from garmin_train.actions.workspace import Preferences, Workspace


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


def get_preferences(workspace: WorkspaceDep) -> Preferences:
    return workspace.settings.preferences()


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
