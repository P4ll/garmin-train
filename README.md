# garmin-train

![Watch with a barbell and a check mark](logo.svg)

[Русская версия](readme_ru.md)

Import strength workouts from Garmin Connect, fix exercises, reps, and weights, and track progress. Edits update the original activity without creating a duplicate.

## Quick start

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run from the project root:

```sh
uv sync --locked
uv run app.py activities
uv run app.py gui
```

`activities` lists recent strength workouts and prompts for Garmin sign-in if needed. The session token is saved locally; the password isn't. Run `activities` again when the session expires.

Open [127.0.0.1:8765](http://127.0.0.1:8765/) to plan your week, sync and link workouts, or edit recorded sets. Syncing and linking don't change Garmin; only saving an edit does.

## Edit a workout

```sh
uv run app.py edit latest
uv run app.py review latest --program back --preview
```

`edit` changes individual sets. Run it without `latest` to pick a workout from a list, or pass an activity ID from `activities`. In the editor, `3 bench press` searches for a replacement for set 3; `measure 3 10 22.5` sets 10 reps at 22.5 kg. Use `.` to keep a value or `-` to clear it.

`review` assigns exercises from a program. Use a name from `programs`, such as [back](programs/back.txt), or a path to a TXT or [TOML](program.example.toml) file. You can also omit `--program` and paste one exercise per line, ending with a line containing only `.`:

```text
Barbell Bench Press — 3 sets
Lat Pull-down — 2 sets
.
```

Save TXT templates without the final period. Use TOML to specify reps and weights per set. The calendar requires a fixed set count for each exercise.

`--preview` doesn't save. Without it, check the workout ID and assign any sets marked `?` before saving. For example, `4 2` assigns exercise 2 from the program to set 4. In either editor, `q` quits without saving and `save` prints a backup path before writing to Garmin. Set count, timing, and rest periods stay unchanged.

To undo an edit, run `uv run app.py restore BACKUP_PATH` with the printed path, check the activity ID, and type `restore`. It refuses to overwrite conflicting changes. If a save fails after writing starts, use the restore command printed in the error; rollback is not automatic.

## Journal and progress

```sh
uv run app.py sync 2026-11-01 2026-11-30
uv run app.py progress "Barbell Bench Press" --days 90
uv run app.py export 2026-11-01 2026-11-30 strength.csv
```

`sync` imports workouts without changing Garmin. `progress` shows the best set and recorded volume by day. `export` reads the local journal and writes one CSV row per working set without overwriting an existing file. Dates are inclusive and use the activity's local date in Garmin.

## Other commands

| Command after `uv run app.py` | What it does |
| --- | --- |
| `catalog [QUERY]` | Search Garmin exercise names, aliases, and codes. |
| `programs` | List saved TXT programs. |
| `convert SOURCE DESTINATION` | Convert TXT ↔ TOML without connecting to Garmin. Conversion to TXT refuses to drop per-set reps or weights. |
| `plan` / `plan set` | View or confirm a weekly schedule. |
| `plan link DATE ACTIVITY_ID` | Link a planned session to an imported activity. |
| `coach [--program PROGRAM]` | Suggest sets, reps, and weights from local history. |
| `coach-login` | Sign in with an eligible ChatGPT plan for optional chat or explanations. |

Use `uv run app.py --help` or add `--help` after a command for its options. For Russian messages and catalog labels, put `--lang ru` before the command.

The coach runs locally by default. `coach --explain` sends recommendations and their rationale to ChatGPT. Browser chat sends your question and up to five previous exchanges. Only with your permission can chat read the nearest plan and request dates, exercises, reps, and weights from the journal. Garmin IDs, credentials, and notes aren't shared.

## Local data

The SQLite journal, calendar, tokens, and backups live in `creds/` by default. Set `GARMIN_TRAIN_HOME` to change the directory. To customize the suggested weekly schedule, put `plan.toml` there with `weekdays` and `programs` lists.

If upgrading from a version that stored the journal in `programs/workouts/`, copy those files to `creds/workouts/` before opening the database. Don't overwrite existing files.

Development: `uv run --locked pytest` and `uv run --locked ruff check .`.
