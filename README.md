# garmin-train

![Watch with a barbell and a check mark](logo.svg)

[Русская версия](readme_ru.md)

Import **recorded strength workouts** from Garmin Connect, correct exercise labels, and track progress. Edits update the existing Garmin activity; they don't create a duplicate.

## Getting started

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run these commands from the project root:

```sh
uv sync --locked
uv run app.py --help
```

Run `uv run app.py gui` and open [127.0.0.1:8765](http://127.0.0.1:8765/) for the local training calendar. It uses the same SQLite journal as the CLI.

`uv` selects Python 3.12 or newer and installs dependencies from `uv.lock`.
The first time you connect to Garmin, enter your email, password, and verification code if prompted. The tool does not store your password. If Garmin issues a token, the tool saves it locally in `creds/tokens/garmin_tokens.json`. Sign in again when the session expires.

The CLI defaults to English. For Russian, put `--lang ru` **before the command**, as in `uv run app.py --lang ru activities`. This changes messages and catalog labels, not commands, input formats, or stored data. Use `-h` or `--help` for help, for example `uv run app.py review --help`.

## Commands

Put the command after `uv run app.py`.

| Command | What it does |
| --- | --- |
| `gui [--port PORT]` | Opens the local browser calendar; edit the week, view training targets, and link imported activities. |
| `activities` | Lists up to 20 recent Garmin strength workouts with their IDs, start times, and names. |
| `edit [ACTIVITY]` | [Edits recorded sets](#edit-recorded-sets) from a numbered list, by ID, or with `latest`. |
| `review ACTIVITY [--program PROGRAM] [--preview]` | [Edits a strength workout](#edit-a-workout). Choose `latest` or an activity ID, then paste a program or select a saved one. |
| `programs` | Lists the saved `.txt` programs in `programs/`. |
| `convert SOURCE DESTINATION` | [Converts a program](#convert-between-txt-and-toml) between `.txt` and `.toml` without connecting to Garmin. |
| `sync START END` | [Imports strength workouts and working sets](#import-and-check-progress) without editing Garmin. |
| `progress EXERCISE [--days DAYS]` | Shows the best set and recorded volume by day. |
| `plan [--week DATE]` | [Shows a scheduled week or a proposal](#weekly-calendar-and-coach). |
| `plan set [DATE=PROGRAM ...]` / `plan link DATE ACTIVITY` | Confirms a week or links a scheduled day to an imported Garmin workout. |
| `coach [--program PROGRAM] [--step-kg EXERCISE=KG] [--explain]` | Suggests working sets, reps, and loads. |
| `coach-login` | Signs in with ChatGPT for optional coach explanations. |
| `export START END FILE.csv` | [Exports sets to CSV](#export-for-analysis) by date from the local workout log. Does not connect to Garmin. |
| `catalog [QUERY] [--muscle MUSCLE] [--sort relevance\|name\|muscle] [--tsv]` | [Looks up Garmin exercises and codes](#exercise-catalog) without connecting to your account. |
| `restore BACKUP_PATH` | [Rolls back saved edits](#undo-edits) from a backup after you confirm. |

## Edit a workout

Sync your watch and choose the target: `latest` means the most recent strength workout; a numeric ID opens that exact activity. To find an ID, run `uv run app.py activities` and read the first column. If the workout isn't listed, copy the number from its Garmin Connect URL (`…/modern/activity/12345678901`).

### Edit recorded sets

```sh
uv run app.py edit         # choose a workout from a numbered list
uv run app.py edit latest  # open the latest strength workout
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
| `2-5 1` or `2, 4-6 1` | Assign exercise 1 to several recorded sets at once. |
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

## Import and check progress

```sh
uv run app.py sync 2026-11-01 2026-11-30
uv run app.py progress BENCH_PRESS/BARBELL_BENCH_PRESS --days 90
```

`sync` uses inclusive local Garmin dates. Running it again updates the same activities and refreshes titles from Garmin without replacing a program name assigned in `review`. Manual set labels are retained where the recorded set and its Garmin code still match. If a workout fails to download, its previous local entry is left intact; the command lists failures and exits with an error.

On first import, `sync` also reads exercise labels from the garmin-train note block. Sets with those labels aren't counted under the retained Garmin exercise codes.

`progress` accepts an exact exercise name, alias, or Garmin code. It shows the heaviest set (breaking ties by reps) and sums recorded weight × reps. Missing measurements are not counted as zero. Garmin labels can be wrong; a broad code such as `BENCH_PRESS` does not identify a specific press variant.

If a broad code matches several recorded names, use the exact name rather than combining their totals. For older entries with a custom label and an uncertain code, use the saved name or review the workout again to confirm the mapping.

## Weekly calendar and coach

In the browser, choose a program for each day or leave it free, then confirm the week. The workout panel shows targets and lets you save the weight increments available for that program. **Sync with Garmin** reads the two weeks ending at the selected week's Sunday or today, whichever comes first. To mark a session complete, choose its actual Garmin activity by date and name. Syncing and linking do not change the activity in Garmin.

To correct a recorded workout, click **Исправить** next to it in the calendar. Change exercises, reps or weight, then select **Сохранить в Garmin**. A backup is created before any write. If another edit changed the activity in the meantime, reopen it before saving.

Search the exercise field by a partial name, alias or Garmin code. For example, `жим сидя на хаммере` shows chest and shoulder press options for a Hammer machine. To edit several sets at once, check them, choose an exercise in the top field and click **Применить**.

To fill the whole draft, select a TXT or TOML file from `programs/` and click **Применить к черновику**. Check the matched sets and any preset measurements before saving. If set counts do not match, assign unresolved sets by hand or keep the Garmin label.

The browser reuses a saved Garmin session. If sign-in is needed, run `uv run app.py activities` once, then return to the browser. Restoring from a backup and CSV export remain in the CLI.

Open **Чат с тренером** to discuss past or upcoming workouts. Sign in with `uv run app.py coach-login` using an eligible ChatGPT plan. ChatGPT receives your question and up to five previous exchanges. Enable **Разрешить тренеру читать журнал** to share the nearest plan and let the coach request workout dates, exercises, reps, and weights from the local journal. This excludes Garmin IDs, credentials, and notes. Access is read-only; uncheck it to stop further lookups. A new chat or server restart clears both the chat and its permission.

By default the calendar proposes Monday, Wednesday, and Friday using `back`, `legs2`, `chest-arm`, and `legs`. To change the usual weekdays or active templates, put a `plan.toml` file in the local data directory (`creds/` by default):

```toml
weekdays = ["tue", "thu", "sat"]
programs = ["back", "legs2", "chest-arm", "legs"]
```

`plan` shows this week's appointments or proposes a week. `plan set` confirms the proposal. To override a single week's schedule, pass the full list of appointments, for example `plan set 2026-12-08=back 2026-12-12=legs`. Use `--week DATE` with `plan` or `plan set` to select another week. Changing defaults does not edit confirmed weeks. A missed workout does not move later appointments or carry over to the next week. After `sync`, use `plan link PLANNED_DATE ACTIVITY_ID` to confirm the actual Garmin workout, even if it was done on a different day.

Calendar templates must give a fixed set count for every exercise.

`coach` uses the next confirmed upcoming workout. For a one-off session, run `coach --program programs/chest-arm.txt` or `coach --program chest-arm`. The template supplies exercises and set counts. The coach uses available history and gives guidance, not a fabricated weight, when there is no comparable history. Supply equipment increments when known, for example `--step-kg 2=2.5` for exercise 2. This doesn't edit the template or Garmin.

By default the coach runs locally. For explanations, run `coach-login`, consent in your browser, then add `--explain` to `coach`. That sends OpenAI the proposed exercises, targets, and reasons, which may summarize recent performance. It does not send Garmin activity IDs, credentials, or notes. Sign-in requires an eligible ChatGPT plan; the explanation does not change the local prescription.

If you signed into an ineligible account or want to switch accounts, finish any running coach commands, remove only `creds/chatgpt/state.json` (or `chatgpt/state.json` inside `GARMIN_TRAIN_HOME`), then run `coach-login` and choose the eligible account. This resets the local ChatGPT registration without changing Garmin credentials, workouts, or plans.

## Export for analysis

### All workouts in the local journal

```sh
uv run app.py export 0001-01-01 9999-12-31 all-strength.csv
```

For a specific period, use `YYYY-MM-DD` dates. Both endpoints are included, based on the workout's local start date in Garmin:

```sh
uv run app.py export 2026-11-01 2026-11-30 november-strength.csv
```

Open the CSV in Excel, Google Sheets, or LibreOffice. Each row is one recorded working set. The columns are `date`, `activity_id`, `program`, `set` (set number), `exercise`, `reps`, `weight_kg`, and `duration_sec`. Unknown values are blank. For example, filter to one exercise to compare weight and reps over time.

`export` reads the local journal. Workouts enter it through `sync` or a successful `save` in `edit` or `review`. After editing directly in Garmin, run `sync` again to refresh the journal. CSV export does not overwrite an existing file.

### Other activities and original Garmin files

For a summary of all activity types, open **Activities → All Activities** in Garmin Connect and select **Export to CSV**. For original activity files, request an archive at [Garmin Account Data Management](https://www.garmin.com/account/datamanagement/) → **Export Your Data**. See [Garmin's export guide](https://support.garmin.com/en-US/?faq=W1TvTPW8JZ6LfJSfK512Q8).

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

Garmin writes sets and the note separately. If a write was attempted but the save failed, the tool reports whether each part was confirmed, unchanged, or unknown on readback and prints a copyable restore command. It does not automatically retry the write or roll it back.

## Local data

Tokens, backups, exercise mappings, and `training.sqlite3` are stored in `creds/` by default. Git ignores this directory. SQLite holds the workout journal and calendar; program templates remain separate. Set `GARMIN_TRAIN_HOME` to use another local data directory.

Existing `workouts/*.json` journal records are imported into SQLite once and left unchanged. Backups remain JSON. If migrating from a release that stored journals under `programs/workouts/`, place them in `creds/workouts/` before opening the database; do not overwrite existing files.

For development, run `uv run --locked pytest` for tests and `uv run --locked ruff check .` for linting.
