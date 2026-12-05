# garmin-train

![Watch with a barbell and a check mark](logo.svg)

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
| `edit ACTIVITY` | [Edits recorded sets directly](#edit-recorded-sets) by activity ID, with an interactive exercise catalog. |
| `review ACTIVITY [--program PROGRAM] [--preview]` | [Edits a strength workout](#edit-a-workout). Choose `latest` or an activity ID, then paste a program or select a saved one. |
| `programs` | Lists the saved `.txt` programs in `programs/`. |
| `convert SOURCE DESTINATION` | [Converts a program](#convert-between-txt-and-toml) between `.txt` and `.toml` without connecting to Garmin. |
| `export START END FILE.csv` | [Exports sets to CSV](#export-for-analysis) by date from the local workout log. Does not connect to Garmin. |
| `catalog [QUERY] [--muscle MUSCLE] [--sort relevance\|name\|muscle] [--tsv]` | [Looks up Garmin exercises and codes](#exercise-catalog) without connecting to your account. |
| `restore BACKUP_PATH` | [Rolls back saved edits](#undo-edits) from a backup after you confirm. |

## Edit a workout

Sync your watch and choose the target: `latest` means the most recent strength workout; a numeric ID opens that exact activity. To find an ID, run `uv run app.py activities` and read the first column. If the workout isn't listed, copy the number from its Garmin Connect URL (`…/modern/activity/12345678901`).

### Edit recorded sets

```sh
uv run app.py edit 12345678901
```

| Input | Result |
| --- | --- |
| `3`, `1-3`, or `1, 3` | Open the full catalog for one working set, a range, or a comma-separated list. You can combine them: `1, 3-5`. |
| `3 bench press` | Open the catalog with a search already applied. |
| `/bench press`, `/`, `n` / `p` | Inside the catalog: search by name, alias, or Garmin code; clear the filter; or turn pages. Matching aliases appear next to the Garmin entry. Enter an exercise number to select it, or `b` to go back. |
| `measure 1, 3 10 22.5` | Set the selected sets to 10 reps at 22.5 kg. Use `.` to keep a value and `-` to clear it. |
| `save` / `q` | Back up and save to Garmin, or quit without saving. |

Edited rows are marked with `*`. Rest periods and timing stay unchanged. If you change a set's exercise, `edit` removes that set's old label from the garmin-train note block. It does not change your own notes.
`edit` keeps the saved program name in CSV. It keeps a saved exercise label only when the same recorded set still has the same Garmin exercise. For older log entries without this information, it uses the Garmin exercise names; a new save in `review` records the program labels again.

### Edit using a program

```sh
uv run app.py review latest
uv run app.py review latest --program back
uv run app.py review 12345678901 --program back --preview
uv run app.py review 12345678901 --program program.toml
```

Without `--program`, paste your program into the terminal. With `--program`, give a name from `uv run app.py programs` or a path to a `.txt` or `.toml` file. You can combine any program source with either target. `--preview` shows proposed assignments and exits without saving. Omit it to open the editor.

### Paste a program

Check the date, name, and ID shown before pasting. Enter one exercise per line, in the order you performed them. The heading is optional. End with a line containing only a period:

```text
# Upper Body
Barbell Bench Press — 3×8 at 60 kg
Lat Pull-down — 2 sets
.
```

From `3×8` the tool reads only the set count (`3`); `3 sets` and `— 3` also work. Leave out the count if the assignment is unambiguous. To assign specific **recorded working sets** rather than rely on order, start every line with a set number (write `1.` rather than `1`), range, or list:

```text
1. Warm-up
2–5 Lat Pull-down
6, 7, 8 T-Bar Row
.
```

Omitted sets are marked `?`. Duplicate and out-of-range numbers are rejected.
Use either recorded set numbers or set counts in the same program, not both.

### Use a saved text program

`--program back` loads [programs/back.txt](programs/back.txt). `--program programs/back.txt` does the same by path, which also works for files outside `programs/`. To save your own program, use the pasted-text format in a UTF-8 `.txt` file, **without** a final period line. Place it in `programs/` to select it by name without the `.txt` extension.
If the name itself ends in `.txt` or `.toml`, `programs` prints the full path instead; pass that path.

### Use a TOML program

Copy the [example](program.example.toml) with `cp program.example.toml program.toml` and pass `--program program.toml`. For each `[[exercises]]`, supply `sets` and either `name` or a code from `catalog` in `garmin`. If you give both, `name` is the display label and the code takes precedence. With `name` alone, the tool uses saved mappings and the catalog just as it does for TXT. Use `garmin = "-"` to keep the original Garmin label and use your name only in the note and CSV.
Unknown fields in an exercise block are reported as errors.

```toml
name = "Lower A"

[[exercises]]
garmin = "SQUAT/GOBLET_SQUAT"
sets = 3
reps = [12, 10, 8]
weight_kg = [20, 22.5, 25]

[[exercises]]
name = "Leg Press"
sets = 2
weight_kg = [".", 80]
```

`reps` and `weight_kg` are optional, independent arrays. Each supplied array must have exactly `sets` entries, in working-set order. Use integers for reps and kilograms for weight, `"."` to keep a value, or `"-"` to clear it. `--preview` shows old and proposed values. If an exercise has a different number of assigned sets, its planned reps and weights are skipped rather than guessed. Manual edits take precedence.

### Check and save edits

Check the workout ID and the proposed set assignments, especially if you performed exercises in a different order. If the set counts don't match, assign every set marked `?`. Use the numbers shown in the editor:

| Input | Result |
| --- | --- |
| `4 2` | Assign exercise 2 from your program to set 4. |
| `4 2 10 22.5` | Do the same and set 10 reps at 22.5 kg. |
| `4 0 . -` | Keep the Garmin exercise (`0`) and rep count (`.`), but clear the weight (`-`). |
| `show` | Show the current edits. |
| `save` | Create a backup and write edits to Garmin. |
| `q` | Quit without saving. |

The same editor works for every program source. Reps and weight change only through explicit TOML values or manual edits. Set counts, timing, rest periods, and durations stay unchanged. When Garmin confirms the save, the workout is added to the local log for export.

The old `latest` and `apply` commands are replaced by `review latest`; add `--program NAME` to use a saved program.

## Convert between TXT and TOML

```sh
uv run app.py convert programs/back.txt back.toml
uv run app.py convert program.example.toml my-program.txt
```

The output extension selects the format; the destination must not exist. Use the result directly with `review --program`. This converts program templates, not recorded workouts; use `export` for workout data.

TXT to TOML uses the same catalog and saved exercise mappings as `review`. Give every exercise a set count, or number the sets from 1 through the last set without gaps or duplicates. In the numbered form, TOML follows the recorded set order, not the order of the text lines. Without a heading, the filename supplies the program name.

TOML to TXT writes `Exercise — 3 [garmin=CATEGORY/CODE]` to preserve codes. `[garmin=-]` keeps an exercise note-only, even if its name normally matches the catalog. The program name must fit on one line. If the TOML contains per-set rep or weight edits, conversion refuses to drop them: remove those fields from a copy if you want a label-only TXT program.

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

`export` reads only `creds/workouts/` (or `workouts/` inside `GARMIN_TRAIN_HOME`). A workout gets there after a successful `save` in `edit` or `review`. Previewing or quitting does not add a workout to the log, and later edits made directly in Garmin do not update it. If there are no saved workouts in the date range, no CSV is created. Use a new filename to export again: the command won't overwrite an existing file.

### Full Garmin Connect history, including workouts you haven't edited

The CLI does not download your entire account history. In Garmin Connect on the web, open **Activities → All Activities** and select **Export to CSV** at the bottom of the list. This is an activity summary, not a set-by-set export. For the original activity files, request an archive at [Garmin Account Data Management](https://www.garmin.com/account/datamanagement/) → **Export Your Data**. See [Garmin's export guide](https://support.garmin.com/en-US/?faq=W1TvTPW8JZ6LfJSfK512Q8).

## Exercise catalog

```sh
uv run app.py catalog
uv run app.py catalog "Barbell Bench Press"
uv run app.py catalog --muscle LATS --sort muscle
uv run app.py catalog --tsv > catalog.tsv
```

With no query, `catalog` shows the full catalog. Search uses Russian and English names, catalog aliases, names saved with `code` in `review`, and Garmin codes. Words can be reordered, and longer words tolerate typos. Matching aliases appear in the table; `--tsv` keeps the original columns. Results are ranked by relevance by default. Use `--sort name` for alphabetical order, `--sort muscle` to group by first primary muscle, or `--muscle` to filter by a primary muscle.

`review` automatically matches names in text programs and TOML exercises without an explicit code, only when the match is unambiguous. For any program format, look up a missing code with `catalog` and enter it **in the editor**, for example `code 1 BENCH_PRESS/BARBELL_BENCH_PRESS` for exercise 1. A successful `save` remembers the mapping for future name-based matching. If there's no Garmin equivalent, the name appears in the note and CSV, and the Garmin exercise field stays unchanged.

The catalog comes from [Garmin](https://connect.garmin.com/web-data/exercises/Exercises.json) and its [Russian localization](https://connect.garmin.com/web-translations/exercise_types/exercise_types_ru.properties). [exercises.tsv](exercises.tsv) contains edited Russian names, the original Garmin titles, codes, primary and secondary muscles, and `aliases` separated by `|`. Automatic matching uses `name_ru`, the English title, and aliases, not the original `garmin_ru` translation.

## Undo edits

When you enter `save`, the tool prints the backup path **before** writing to Garmin. Pass that exact path:

```sh
uv run app.py restore 'creds/backups/BACKUP-FILE.json'
```

Check the ID in the prompt and type `restore`. This reverses the changes to sets and notes, and restores the previous local log entry (or removes it if there wasn't one). It leaves untouched set fields as they are and refuses to overwrite conflicting changes.
The tool also refuses the rollback if the local log no longer matches the backup. A backup from an older version cannot overwrite a different log entry if the tool cannot verify which save created it.
Only one command using the same local data directory can save or restore a given workout at a time. This does not lock the activity in Garmin Connect itself.

The Garmin interface is unofficial. Sets and notes are saved in separate requests, so a network failure may save only part of the edit. Check the activity in Garmin and use the backup to roll it back.

## Local data

By default, tokens, backups, the workout log, and learned exercise mappings are stored in `creds/` in the project root. Git ignores that directory; the `.txt` programs in `programs/` are separate. Set `GARMIN_TRAIN_HOME` before running commands to store local data in a different directory.

When upgrading from an older version, create `creds/` with mode `700`. Copy `tokens/`, `backups/`, and `aliases.json`, if present, from `~/.local/share/garmin-train/` (or your old `GARMIN_TRAIN_HOME`), and move `programs/workouts/` to `creds/workouts/`. Do not overwrite existing files.

For development, run `uv run --locked pytest` for tests and `uv run --locked ruff check .` for linting.
