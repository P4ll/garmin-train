from functools import partial
from pathlib import Path

from garmin_train.repository import chatgpt
from garmin_train.repository.filesystem import files, preferences, programs
from garmin_train.repository.garmin.garmin import ExpiredSessionError, GarminRepository
from garmin_train.repository.garmin.watch import WatchUploads, watch_program
from garmin_train.repository.sqlite import chats, database, editor
from garmin_train.repository.sqlite.calendar import Calendar
from garmin_train.repository.sqlite.journal import Journal
from garmin_train.services.programs.program_format import format_toml
from garmin_train.services.programs.programs import Library
from garmin_train.services.workspace import Assistant, GarminAccess, Settings, Workspace

SERVICE_ERRORS = Journal.errors + GarminRepository.errors


def _library(root: Path) -> Library:
    return Library(
        list_programs=files.list_programs,
        builtins=files.program_template_paths,
        personal=partial(programs.user_programs, root),
        reference=partial(programs.program_reference, root),
        read_source=programs.read_program_source,
        read_versioned=programs.read_versioned_program,
        read_aliases=partial(files.read_aliases, root),
        catalog=files.exercise_catalog,
        store=partial(programs.save_program, root),
        write=files.write_program,
    )


def _garmin(root: Path) -> GarminAccess:
    return GarminAccess(
        errors=GarminRepository.errors,
        expired=ExpiredSessionError,
        connected=partial(GarminRepository.connected, root),
        resume=lambda: GarminRepository.resume(root),
        sign_in=lambda email, password, prompt: GarminRepository.sign_in(root, email, password, prompt_mfa=prompt),
        begin_login=partial(GarminRepository.begin_login, root),
        finish_login=partial(GarminRepository.finish_login, root),
        watch_program=watch_program,
        uploads=WatchUploads(root),
    )


def _settings(root: Path) -> Settings:
    return Settings(
        preferences=partial(preferences.preferences, root),
        save_preferences=partial(preferences.save_preferences, root),
        sync_status=partial(preferences.sync_status, root),
        save_sync_status=partial(preferences.save_sync_status, root),
        clear_sync_status=partial(preferences.clear_sync_status, root),
        database_backup=partial(database.database_backup, root),
    )


def _assistant(root: Path) -> Assistant:
    return Assistant(
        connected=partial(chatgpt.connected, root),
        login=partial(chatgpt.login, root),
        explain=partial(chatgpt.explain_plan, root),
        conversations=partial(chats.conversations, root),
        messages=partial(chats.messages, root),
        reply=lambda turn, context, read: chatgpt.coach_reply(root, turn, context=context, journal_read=read),
        save_turn=partial(chats.save_turn, root),
    )


def build_workspace(root: Path) -> Workspace:
    library = _library(root)
    return Workspace(
        calendar=Calendar(root, library.parse, format_toml),
        journal=Journal(root),
        library=library,
        garmin=_garmin(root),
        settings=_settings(root),
        assistant=_assistant(root),
        write_csv=files.write_csv,
        editor_history=lambda prior, title, suggestions: editor.editor_history(root, prior, title, suggestions=suggestions),
        save_corrections=partial(editor.save_corrections, root),
    )
