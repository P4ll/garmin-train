# garmin-train

![Watch with a barbell and a check mark](logo.svg)

[Русская версия](readme_ru.md)

Import strength workouts from Garmin Connect, fix exercises, reps, and weights, and track progress. Edits update the original activity without creating a duplicate.

## Quick start

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run from the project root:

```sh
make run
```

Open [127.0.0.1:8765](http://127.0.0.1:8765/) and sign in to Garmin in Settings. Use one account per data directory. The session token is saved locally; the password isn't. `uv run app.py activities` also supports sign-in from a terminal. Use **Settings → Stop application** to quit.

## Using the web app

- Today shows the next workout and coaching advice, or a review after today's workout is imported. It also highlights the daily maximum weight for a frequent exercise over the past 90 days. On mobile, find Programs, Chat and Settings under More.
- Opening Today refreshes the past 14 days at most every 15 minutes. Change this or import a different period in Settings. Browser reminders are opt-in and checked on the home page.
- Browse workouts offline in Journal. Filter by dates or exercise, open a workout, and select an exercise to see its progress. Review edits before saving them to Garmin. To undo an edit, open Settings and select its backup.
- Open a workout in Journal and choose Rename. Saving only in the journal works offline and keeps the name across imports. To rename the Garmin activity too, review its current and new names and confirm. This does not rename the planned program.
- After sync, open a workout from Home or Journal for a local review. It compares recorded sets with the linked plan or suggests a match within seven days. Confirm the link yourself. Calendar, Gym, coaching and review use the program saved when you confirmed the week. Save the week again to apply template edits to unfinished sessions. Older entries without a saved copy use the current template. A record means a better set by weight, then reps, compared with earlier days. Coaching suggestions do not change the program.
- Create or copy a program in Programs or start from a recorded workout. Set per-set targets and rest, then schedule it in Calendar. Moving and unlinking sessions only affect the local plan.
- Mark a set complete to advance and start the rest timer. Shorten, extend or skip the rest. These marks reset on reload and are never sent to Garmin. Record the actual workout on your watch.
- Download a self-contained HTML copy for your phone and transfer it privately. The file includes previous results. For full access, use SSH local forwarding as described in Settings; never expose the unauthenticated server directly to the network.
- Sending a program creates a new Garmin Connect workout and requests delivery to the last synced device. The app remembers uploads across browsers and restarts. To resend the same workout for that date, use the Connect library. If the upload was interrupted, check that the workout is missing there before retrying.
- Sign in to ChatGPT from Settings. Chat history is stored locally. The SQLite download contains the journal, calendar and conversations, not tokens, program files or edit backups.

## Smart coach

- Open an upcoming session in Calendar. Set weight increments and optional goals per exercise and program. A goal such as 100 kg for 5 reps needs both numbers in one set. Outside a cycle the goal sets the upper rep target. Explicit program targets take priority.
- Optionally choose a cycle start week: two hypertrophy weeks (8–12 reps), one strength week (4–6), one recovery week (6–8), then repeat. You can also select a single deload week. Recovery targets about 85% of the working load, rounded down to the available increment.
- Rate sets in Journal using RIR (reps left) or RPE (6–10). RPE 9 means one rep left. Ratings stay local, not in Garmin.
- The coach considers up to eight sessions in 12 weeks. Load increases require a known increment and two recent successes with matching loads. Mixed loads progress by set. Near-failure effort blocks increases. Repeated strain or missed reps can prompt a deload suggestion, never an automatic schedule change. Four comparable sessions without rep progress can trigger plateau advice.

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

The coach runs locally by default. `coach --explain` sends recommendations and their rationale to ChatGPT. When you send a browser chat message, ChatGPT receives your question, up to five previous exchanges, and the upcoming workout plan. It can request dates, exercises, reps, and weights from the journal, but cannot edit it. Garmin IDs, credentials, and notes aren't shared.

## Local data

The SQLite journal, calendar, tokens, and backups live in `creds/` by default. Set `GARMIN_TRAIN_HOME` to change the directory. To customize the suggested weekly schedule, put `plan.toml` there with `weekdays` and `programs` lists.

If upgrading from a version that stored the journal in `programs/workouts/`, copy those files to `creds/workouts/` before opening the database. Don't overwrite existing files.

Development: `make test` runs pytest; `make lint` runs Ruff, mypy and Import Linter. Import rules are in [linters/](linters/).
