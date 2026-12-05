# garmin-train

A local tool for Garmin strength workouts. Apply your program to recorded sets,
save the edits to the same Garmin Connect activity, and export the results as
CSV. Keep using your watch and recording workouts as usual.

## Installation

Install [uv](https://docs.astral.sh/uv/getting-started/installation/). It will
select Python 3.12 or later and install the dependencies from `uv.lock`:

```sh
uv sync --locked
```

Run tests with `uv run --locked pytest`.
Run the linter with `uv run --locked ruff check .`.

## CLI language

English (`en`) is the default. To use Russian (`ru`), put the global `--lang`
option before the command:

```sh
uv run app.py --lang ru catalog
```

The language setting changes displayed messages, catalog exercise names, and
muscle labels. It does not change commands, flags, accepted workout inputs, or
stored data.

## Ready-made programs

Exercise lists live in `programs/`, for example [Back](programs/back.txt) and
[Legs and Abs](programs/legs2.txt).

```sh
uv run app.py programs
uv run app.py apply back --preview
uv run app.py apply back
uv run app.py apply legs2
```

`apply` opens a preview of the selected program against your latest strength
activity. Only `save` writes changes to Garmin; `q` cancels. Weight, reps,
timing, and set count stay the same. If the number of recorded sets doesn't
match the program, assign the exercises manually: the tool won't guess where
the order shifted.

To add a training day, put a UTF-8 `.txt` file in `programs/`. Use the same
format as the text you paste into `latest`, but omit the final period: add a
heading such as `# Legs`, then one exercise per line, for example
`Leg Press — 4 sets`. Pass the filename without `.txt` to `apply`.

## Apply a text program to your latest strength workout

Sync your watch and run:

```sh
uv run app.py latest
```

On your first sign-in, enter your username, password, and, if Garmin asks,
verification code in the terminal. The tool does not store your password.
Later runs use the local tokens in `creds/tokens/garmin_tokens.json`. Sign in
again if Garmin no longer accepts the session.

Paste the exercises in the order you performed them, one per line. The heading
is optional. End your input with a period on its own line:

```text
# Upper Body A
1. Bench Press — 3×8 at 60 kg
2. Lat Pull-down — 2 sets
.
```

`3×8`, `3 sets`, and `— 3` tell the tool how many recorded sets to assign to an
exercise. If you omit a count and there is only one way to assign the sets,
the tool infers the count from the recording. In `latest`, **set count,
weight, reps, rest periods, and timing stay unchanged**, even if your text
specifies different numbers.

Instead of counts, you can use **set numbers from the Garmin table**:
`1. Warm-up`, `2–5 Lat Pull-down`, `6, 7, 8 T-Bar Row`. In this format, start
every line with a number, a list of numbers, or a range. Assign any omitted sets
manually. Duplicate and out-of-range set numbers are rejected.

Check the assignments before saving. If the tool can't assign sets
unambiguously, enter an exercise for each set marked `?`: `4 2` assigns
exercise 2 to set 4; `4 0` keeps the original Garmin exercise. Enter `save` to
write changes or `q` to cancel. `latest --preview` shows the result without
writing anything.

The tool looks for unambiguous matches in the local catalog. If an exercise
doesn't match, find its code with `uv run app.py catalog "Barbell Bench Press"`
and enter, for example, `code 1 BENCH_PRESS/BARBELL_BENCH_PRESS` in the editor.
The tool remembers the mapping after a successful save. If the catalog has no
equivalent, your exercise name appears in the activity note and CSV, and the
Garmin exercise field stays unchanged.

Export reviewed workouts for a date range, including both endpoints:

```sh
uv run app.py export 2026-11-01 2026-12-31 strength.csv
```

## Exercise catalog

[`exercises.tsv`](exercises.tsv) is the bilingual reference catalog in this
repository. It contains a readable Russian name, the original Garmin titles
in Russian and English, the exercise code, primary and secondary muscles, and
synonyms (`aliases`, separated by `|`).

```sh
uv run app.py catalog
uv run app.py catalog --sort muscle
uv run app.py catalog --muscle lats
uv run app.py catalog "Kneeling Cable Crunch" --muscle ABS
uv run app.py catalog --sort muscle | less
uv run app.py catalog --tsv > catalog.tsv
```

By default, the catalog prints a table that wraps long lines. `--sort muscle`
groups exercises by their first primary muscle, and `--muscle` filters by any
primary muscle. On narrow screens, the output uses one column instead of two.
Use `--tsv` to import the catalog into a spreadsheet or another script. The
TSV output keeps both the `Garmin (RU)` and `Garmin (EN)` columns.

English output uses Garmin's English titles. Both languages remain searchable
regardless of the display language. Automatic workout matching uses `name_ru`,
the English title, and `aliases`, but not potentially incorrect names from
`garmin_ru`. If there is more than one match, the tool doesn't choose for you.

The data comes from [Garmin's public exercise catalog](https://connect.garmin.com/web-data/exercises/Exercises.json)
and its [Russian localization](https://connect.garmin.com/web-translations/exercise_types/exercise_types_ru.properties).
Some Russian names were clarified by hand; the rest are based on Garmin's
localization. If Garmin doesn't list muscles or a Russian translation, the
corresponding field is blank. Entries without an English title use a name
derived from the Garmin code.

## Saved TOML templates

1. Copy `program.example.toml` to `program.toml`. List the exercises **in the
   order you perform them**, specify the number of sets (including any
   recorded warm-up), and look up the Garmin codes:

   ```sh
   uv run app.py catalog squat
   ```

   You can use a category alone, such as `SQUAT`. If the catalog has no
   equivalent, omit `garmin`: the original exercise in the Garmin table stays
   unchanged, and your exact name appears in the activity note and CSV.

2. Sync your watch and find the activity ID:

   ```sh
   uv run app.py activities
   ```

3. Preview the proposed changes without saving, then open the editor:

   ```sh
   uv run app.py review ID program.toml --preview
   uv run app.py review ID program.toml
   ```

   If the set counts match, the tool suggests exercises in program order.
   Check the suggestions if you changed the order. If the counts differ,
   assign every recorded set explicitly. The tool does not create new sets
   from the plan. `4 2` assigns exercise 2 to set 4; `4 2 10 22.5` also sets
   its reps to 10 and its weight to 22.5 kg; `4 0 . -` keeps Garmin's exercise
   name and rep count but clears the weight. `show` previews the changes, `q`
   cancels, and `save` writes the changes. Rest periods, timing, and set
   durations stay unchanged.

4. Export workouts reviewed with the tool for a date range, including both
   endpoints:

   ```sh
   uv run app.py export 2026-11-01 2026-12-31 strength.csv
   ```

   The CSV has one row per working set, including your exercise name, actual
   reps, weight in kg, and duration. Unknown values are left blank. After
   `save`, the tool stores the reviewed workout in `creds/workouts/<ID>.json`.
   Export reads these files and does not pull in later manual edits from
   Garmin. Git does not track local workout history; it tracks the `.txt`
   templates in `programs/` separately.

## Rollback

Before writing changes, the tool prints the path to the backup. To restore
the sets and activity note, run `uv run app.py restore BACKUP_PATH` and enter
`restore`. If the activity in Garmin has changed since the save, the tool
refuses to overwrite those changes. Rollback also restores the local record
in `creds/workouts/`.

Local state—tokens, backups, workout history, and saved exercise
mappings—lives in `creds/` at the repository root. Git ignores the directory.
Set `GARMIN_TRAIN_HOME` to use a different directory for all local state.

When upgrading an older copy, create `creds/` with permissions `700`. Copy
`tokens/`, `backups/`, and `aliases.json`, if present, from
`~/.local/share/garmin-train/` (or your old `GARMIN_TRAIN_HOME`) into `creds/`.
Copy `programs/workouts/` to `creds/workouts/`. Do not overwrite existing files.

The Garmin Connect interface is unofficial. Saving sets and saving the
activity note are separate requests, so a network failure may leave only one
change saved. If that happens, inspect the activity, then use the backup to
roll back.
