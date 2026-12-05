# garmin-train

[Русская версия](readme_ru.md)

Fix exercise labels in **recorded strength workouts** in Garmin Connect and export your saved sets to CSV. Record and sync your workout as usual, then check which exercises Garmin assigned to your sets. Edits update the existing Garmin activity; they don't create a duplicate.

## Getting started

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run these commands from the project root:

```sh
uv sync --locked
uv run app.py --help
```

`uv` selects Python 3.12 or newer and installs dependencies from `uv.lock`.
The first time you connect to Garmin, enter your email, password, and verification code if prompted. The tool does not store your password. If Garmin issues a token, the tool saves it locally in `creds/tokens/garmin_tokens.json`. Sign in again when the session expires.

The CLI defaults to English. For Russian, put `--lang ru` **before the command**, as in `uv run app.py --lang ru activities`. This changes messages and catalog labels, not commands, input formats, or stored data. Use `-h` or `--help` for help, for example `uv run app.py review --help`.

## Commands

Put the command after `uv run app.py`.

| Command | What it does |
| --- | --- |
| `activities` | Lists up to 20 recent Garmin strength workouts with their IDs, start times, and names. |
| `review ID PROGRAM [--preview]` | [Opens a specific workout](#edit-a-specific-workout) by ID. Accepts a `.txt` program to correct exercise labels or a TOML program to also edit reps and weight. |
| `latest [--preview]` | [Opens the latest strength workout](#edit-the-latest-workout-with-a-pasted-program) and asks you to paste your program. Updates exercise assignments and, when needed, the activity note. |
| `programs` | Lists the saved `.txt` programs in `programs/`. |
| `apply NAME [--preview]` | [Applies a saved program](#edit-the-latest-workout-with-a-saved-program) to the latest strength workout without asking you to paste it. |
| `export START END FILE.csv` | [Exports sets to CSV](#export-for-analysis) by date from the local workout log. Does not connect to Garmin. |
| `catalog [QUERY] [--muscle MUSCLE] [--sort name\|muscle] [--tsv]` | [Looks up Garmin exercises and codes](#exercise-catalog) without connecting to your account. |
| `restore BACKUP_PATH` | [Rolls back saved edits](#undo-edits) from a backup after you confirm. |

For `review`, `latest`, and `apply`, `--preview` shows the proposed set assignments and exits without saving. Omit the flag to open the editor. Nothing is written to Garmin until you enter `save`.

## Edit a specific workout

Say you want to fix yesterday's leg workout but have already synced a newer one. Use `review` with an activity ID: `latest` and `apply` always select the most recent strength workout and do not accept an ID.

### Use a saved text program

Run `uv run app.py activities` to find the activity ID, then pass the path to the program. Replace `12345678901` with your ID:

```sh
uv run app.py review 12345678901 programs/back.txt --preview
uv run app.py review 12345678901 programs/back.txt
```

This works like `apply`, but opens the workout you specify. Check the exercise assignments, then enter `save` to write the edits or `q` to quit. Reps and weight stay unchanged.

### Use a TOML program

1. **Find the workout.** Run `uv run app.py activities` and take the ID from the first column. If the workout isn't listed, open it in Garmin Connect and copy the number from the URL, for example `…/modern/activity/12345678901`.
2. **Prepare your program.** Copy the [example](program.example.toml) with `cp program.example.toml program.toml`. List the exercises in the order you performed them, setting `name` and `sets` in each `[[exercises]]` block. Include warm-up sets if Garmin recorded them as working sets. Set `garmin` to a catalog code such as `SQUAT/GOBLET_SQUAT`, or use a category alone, such as `SQUAT`. If there's no matching code, omit `garmin`: your exercise name will appear in the activity note and CSV, and the exercise in Garmin's table will stay unchanged.
3. **Preview the proposed edits.** Replace `12345678901` with your activity ID:

   ```sh
   uv run app.py review 12345678901 program.toml --preview
   ```

   If the number of working sets matches the program, the tool assigns exercises in program order. Check the assignments if you performed them in a different order. If the counts don't match, assign the sets marked `?` before saving. `review` does not add sets from the program or change timing, rest periods, or set durations.
4. **Open the editor and save.** Run the same command without `--preview`:

   ```sh
   uv run app.py review 12345678901 program.toml
   ```

   At the `>` prompt, use the numbers shown in the editor, not the line numbers in the TOML file:

   | Input | Result |
   | --- | --- |
   | `4 2` | Assign exercise 2 from your program to set 4. |
   | `4 2 10 22.5` | Do the same and set 10 reps at 22.5 kg. |
   | `4 0 . -` | Keep the original Garmin exercise (`0`) and rep count (`.`), but clear the weight (`-`). |
   | `show` | Show the current edits. |
   | `save` | Create a backup and write edits to Garmin. |
   | `q` | Quit without saving. |

   Wait for Garmin to confirm the update. Once saved, the workout is added to the local log and can be exported.

## Edit the latest workout with a pasted program

Sync your watch, then run:

```sh
uv run app.py latest
```

Check the date and name of the selected workout. Paste one exercise per line in the order you performed them. The heading is optional. A line containing only a period ends the input:

```text
# Upper Body
Barbell Bench Press — 3×8 at 60 kg
Lat Pull-down — 2 sets
.
```

From `3×8`, the tool reads only the set count (`3`); you can also write `3 sets` or `— 3`. Leave the count out if the tool can infer the assignment unambiguously. `latest` does not change weight, reps, set counts, set timing or duration, or rest periods.

If your workout differed from the program order, you can specify **recorded working-set numbers** instead of counts:

```text
1. Warm-up
2–5 Lat Pull-down
6, 7, 8 T-Bar Row
.
```

Start each line with a number, range, or list. Omitted sets are marked `?`; duplicate and out-of-range numbers are rejected. In the editor, `4 2` assigns exercise 2 to set 4, and `4 0` keeps the original Garmin exercise. Review with `show`, then enter `save` or `q`.

## Edit the latest workout with a saved program

```sh
uv run app.py programs
uv run app.py apply back --preview
uv run app.py apply back
```

`back` is the name of [programs/back.txt](programs/back.txt) without the extension. You can choose another program, such as [legs2](programs/legs2.txt). To add your own, save a UTF-8 `.txt` file in `programs/` with a heading such as `# Legs` and one exercise per line, for example `Leg Press — 4 sets`. **Do not** add a final line containing a period. Pass the filename without `.txt` to `apply`.

`apply` uses the same editor as `latest`: weight, reps, and set durations stay unchanged. If the set counts don't match, assign the sets marked `?` yourself. Enter `save` to write the edits.

## Export for analysis

### All workouts saved with garmin-train

```sh
uv run app.py export 0001-01-01 9999-12-31 all-strength.csv
```

For a specific period, use `YYYY-MM-DD` dates. Both endpoints are included, based on the workout's local start date in Garmin:

```sh
uv run app.py export 2026-11-01 2026-11-30 november-strength.csv
```

Open the CSV in Excel, Google Sheets, or LibreOffice. Each row is one recorded working set. The columns are `date`, `activity_id`, `program`, `set` (set number), `exercise`, `reps`, `weight_kg`, and `duration_sec`. Unknown values are blank. For example, filter to one exercise to compare weight and reps over time.

`export` reads only `creds/workouts/` (or `workouts/` inside `GARMIN_TRAIN_HOME`). A workout gets there after a successful `save` in `review`, `latest`, or `apply`. Previewing or quitting does not add a workout to the log, and later edits made directly in Garmin do not update it. If there are no saved workouts in the date range, no CSV is created. Use a new filename to export again: the command won't overwrite an existing file.

### Full Garmin Connect history, including workouts you haven't edited

The CLI does not download your entire account history. In Garmin Connect on the web, open **Activities → All Activities** and select **Export to CSV** at the bottom of the list. This is an activity summary, not a set-by-set export. For the original activity files, request an archive at [Garmin Account Data Management](https://www.garmin.com/account/datamanagement/) → **Export Your Data**. See [Garmin's export guide](https://support.garmin.com/en-US/?faq=W1TvTPW8JZ6LfJSfK512Q8).

## Exercise catalog

```sh
uv run app.py catalog
uv run app.py catalog "Barbell Bench Press"
uv run app.py catalog --muscle LATS --sort muscle
uv run app.py catalog --tsv > catalog.tsv
```

With no query, `catalog` shows the full catalog. You can search Russian and English names regardless of the CLI language. `--muscle` filters by the name or code of any primary muscle. `--sort name` (the default) sorts by exercise name; `--sort muscle` groups by the first primary muscle. `--tsv` produces tab-separated output and keeps both Garmin title columns.

In `latest` and `apply`, the tool matches exercise names automatically only when the match is unambiguous. If there's no automatic match, look up the code with `catalog` and enter it **in the editor**, for example `code 1 BENCH_PRESS/BARBELL_BENCH_PRESS` for exercise 1. The tool remembers the mapping after a successful `save`. If there's no Garmin equivalent, leave the exercise without a code: your name appears in the note and CSV, and the Garmin exercise field stays unchanged.

The catalog comes from [Garmin](https://connect.garmin.com/web-data/exercises/Exercises.json) and its [Russian localization](https://connect.garmin.com/web-translations/exercise_types/exercise_types_ru.properties). [exercises.tsv](exercises.tsv) contains edited Russian names, the original Garmin titles, codes, primary and secondary muscles, and `aliases` separated by `|`. Automatic matching uses `name_ru`, the English title, and aliases, not the original `garmin_ru` translation.

## Undo edits

When you enter `save`, the tool prints the backup path **before** writing to Garmin. Pass that exact path:

```sh
uv run app.py restore 'creds/backups/BACKUP-FILE.json'
```

Check the ID in the prompt and type `restore`. This restores the original sets and note, as well as the previous local log entry (or removes it if there wasn't one). If the current data doesn't match the corresponding values from before or after the edit in the backup, the tool won't overwrite it.

The Garmin interface is unofficial. Sets and notes are saved in separate requests, so a network failure may save only part of the edit. Check the activity in Garmin and use the backup to roll it back.

## Local data

By default, tokens, backups, the workout log, and learned exercise mappings are stored in `creds/` in the project root. Git ignores that directory; the `.txt` programs in `programs/` are separate. Set `GARMIN_TRAIN_HOME` before running commands to store local data in a different directory.

When upgrading from an older version, create `creds/` with mode `700`. Copy `tokens/`, `backups/`, and `aliases.json`, if present, from `~/.local/share/garmin-train/` (or your old `GARMIN_TRAIN_HOME`), and move `programs/workouts/` to `creds/workouts/`. Do not overwrite existing files.

For development, run `uv run --locked pytest` for tests and `uv run --locked ruff check .` for linting.
