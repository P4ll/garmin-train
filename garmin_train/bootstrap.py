from functools import partial
from pathlib import Path
from sqlite3 import Error as SQLiteError

from garmin_train.application.workspace import (
    Assistant,
    GarminAccess,
    Library,
    Settings,
    Workspace,
)
from garmin_train.repositories import (
    chatgpt,
    chats,
    cycle,
    editor,
    files,
    preferences,
    programs,
)
from garmin_train.repositories.calendar import Calendar
from garmin_train.repositories.constants.garmin import GARMIN_ERRORS, TOKEN_FILE
from garmin_train.repositories.garmin import ExpiredSessionError, GarminRepository
from garmin_train.repositories.journal import Journal
from garmin_train.repositories.watch import watch_program

SERVICE_ERRORS = (SQLiteError, *GARMIN_ERRORS)


def build_workspace(root: Path) -> Workspace:
    return Workspace(
        calendar=Calendar(root),
        journal=Journal(root),
        library=Library(
            list_programs=files.list_programs,
            builtins=files.program_template_paths,
            personal=partial(programs.user_programs, root),
            source=partial(programs.read_program_source, root),
            load=partial(programs.load_counted_program, root),
            versioned=lambda path: programs.load_versioned_program(path, root),
            parse=lambda data: programs.parse_program(data, root),
            save=partial(programs.save_program, root),
            convert=partial(programs.convert_program, root),
        ),
        garmin=GarminAccess(
            errors=GARMIN_ERRORS,
            expired=ExpiredSessionError,
            connected=lambda: (root / TOKEN_FILE).is_file(),
            resume=lambda: GarminRepository.resume(root),
            sign_in=lambda email, password, prompt: GarminRepository.sign_in(root, email, password, prompt_mfa=prompt),
            begin_login=partial(GarminRepository.begin_login, root),
            finish_login=partial(GarminRepository.finish_login, root),
            watch_program=watch_program,
        ),
        settings=Settings(
            preferences=partial(preferences.preferences, root),
            save_preferences=partial(preferences.save_preferences, root),
            sync_status=partial(preferences.sync_status, root),
            save_sync_status=partial(preferences.save_sync_status, root),
            clear_sync_status=partial(preferences.clear_sync_status, root),
            database_backup=partial(files.database_backup, root),
        ),
        assistant=Assistant(
            connected=partial(chatgpt.connected, root),
            login=partial(chatgpt.login, root),
            explain=partial(chatgpt.explain_plan, root),
            conversations=partial(chats.conversations, root),
            messages=partial(chats.messages, root),
            reply=lambda turn, context, read: chatgpt.coach_reply(root, turn, context=context, journal_read=read),
            save_turn=partial(chats.save_turn, root),
        ),
        save_plan=partial(cycle.save_plan, root),
        logs=partial(files.workout_logs, root),
        write_csv=files.write_csv,
        editor_history=lambda prior, title, suggestions: editor.editor_history(root, prior, title, suggestions=suggestions),
        save_corrections=partial(editor.save_corrections, root),
    )
