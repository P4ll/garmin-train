from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path, PurePath
from typing import Protocol

from garmin_train.errors import ConflictError, InputError, StorageError
from garmin_train.models.exercise import Catalog, Exercise, Measurements
from garmin_train.models.program import DraftRow, Program
from garmin_train.services.ports import Journal
from garmin_train.services.programs.catalog import format_code, normalize
from garmin_train.services.programs.program_format import (
    format_text,
    format_toml,
    ordered_exercises,
    parse_text_program,
    parse_toml_program,
    resolve_codes,
)


def is_warmup(exercise: Exercise) -> bool:
    return (exercise.code is not None and exercise.code[0] == "WARM_UP") or normalize(exercise.name) in {
        "warm up", "разминка", "warmup"
    }


def require_set_counts(exercises: Iterable[Exercise]) -> None:
    if any(exercise.count is None or exercise.count < 1 for exercise in exercises):
        raise InputError("The coach needs a program with fixed set counts.")


def program_name(reference: str) -> str:
    path = PurePath(reference)
    return path.stem if path.suffix.lower() in (".txt", ".toml") else reference


class ProgramReference(Protocol):
    def __call__(self, reference: str, *, from_config: bool = False) -> str: ...


@dataclass(frozen=True)
class Library:
    reference: ProgramReference
    list_programs: Callable[[], Iterator[str | Path]]
    builtins: Callable[[], dict[str, Path]]
    personal: Callable[[], dict[str, Path]]
    read_source: Callable[[str], str | Mapping[str, object]]
    read_versioned: Callable[[Path], tuple[Mapping[str, object], str]]
    read_aliases: Callable[[], Mapping[str, str]]
    catalog: Callable[[], Catalog]
    store: Callable[[str | None, str | None, str, str], str | None]
    write: Callable[[Path, str], None]

    def templates(self) -> dict[str, Path]:
        return self.builtins() | self.personal()

    def parse(self, data: Mapping[str, object]) -> Program:
        catalog = self.catalog()
        name, exercises, keys = parse_toml_program(data, catalog)
        if keys:
            exercises = resolve_codes(exercises, keys, self.read_aliases(), catalog)
        return name, exercises

    def versioned(self, path: Path) -> tuple[str, list[Exercise], str]:
        data, version = self.read_versioned(path)
        name, exercises = self.parse(data)
        return name, exercises, version

    def source(self, reference: str) -> str | Program:
        data = self.read_source(reference)
        return data if isinstance(data, str) else self.parse(data)

    def load(self, reference: str) -> Program:
        source = self.source(reference)
        if not isinstance(source, str):
            return source
        name, exercises, numbered = parse_text_program(
            source, program_name(reference), self.read_aliases(), self.catalog()
        )
        if numbered is not None:
            raise InputError("The coach needs a program with set counts, not recorded set numbers.")
        require_set_counts(exercises)
        return name, exercises

    def save(self, filename: str | None, version: str | None, name: str, exercises: list[Exercise]) -> str | None:
        return self.store(filename, version, name, format_toml(name, exercises))

    def convert(self, source: Path, destination: Path) -> None:
        match source.suffix.lower(), destination.suffix.lower():
            case ".txt", ".toml":
                text = self.read_source(str(source))
                assert isinstance(text, str)
                name, exercises, numbered = parse_text_program(text, source.stem, self.read_aliases(), self.catalog())
                output = format_toml(name, ordered_exercises(exercises, numbered))
            case ".toml", ".txt":
                output = format_text(*self.load(str(source)))
            case _:
                raise InputError("Use a .txt source and .toml destination, or vice versa.")
        try:
            self.write(destination, output)
        except FileExistsError as exc:
            raise ConflictError("The destination already exists: {path}", path=destination) from exc
        except OSError as exc:
            raise StorageError("Could not save {path}. Check free space and permissions.", path=destination) from exc


def _measurements(row: Measurements) -> tuple[str, str]:
    reps = weight = ""
    if "repetitionCount" in row:
        reps = "-" if row["repetitionCount"] is None else str(row["repetitionCount"])
    if (raw_weight := row.get("weight")) is not None:
        weight = "-" if raw_weight == -1 else str(raw_weight / 1000)
    return reps, weight


def draft(exercises: Sequence[Exercise]) -> list[DraftRow]:
    rows = []
    for exercise in exercises:
        count = exercise.count
        assert count is not None  # The library loads programs with fixed set counts.
        rows.append(DraftRow(
            name=exercise.name,
            code=format_code(exercise.code) if exercise.code else "-",
            rest="" if exercise.rest_seconds is None else str(exercise.rest_seconds),
            sets=[_measurements(row) for row in exercise.measurements] if exercise.measurements else [("", "")] * count,
        ))
    return rows


def journal_draft(journal: Journal, ident: int) -> tuple[str, list[DraftRow]] | None:
    if (log := journal.read(ident)) is None:
        return None
    catalog = journal.catalog()
    note_only, keys = set(log.get("note_only") or ()), log.get("label_keys") or ()

    def rows() -> Iterator[tuple[tuple[str, str], tuple[str, str]]]:
        for index, (number, raw_label, reps, weight, _) in enumerate(log["sets"]):
            label = raw_label if isinstance(raw_label, str) else ""
            code = label if label in catalog else "-"
            if number in note_only:
                code = "-"
            elif code == "-" and index < len(keys) and (key := keys[index]):
                recorded = format_code([part for part in key[2:] if isinstance(part, str)])
                if recorded in catalog:
                    code = recorded
            if label == code and code in catalog:
                label = catalog[code]["name_ru"] or label
            yield (
                (label or "Упражнение без названия", code),
                ("" if reps is None else str(reps), "" if weight is None else str(weight)),
            )

    exercises = [
        DraftRow(name=name, code=code, rest="", sets=[values for _, values in group])
        for (name, code), group in groupby(rows(), key=lambda row: row[0])
    ]
    return log.get("program") or f"Тренировка {log['date']}", exercises


def summaries(library: Library, paths: dict[str, Path]) -> Iterator[tuple[str, str, list[Exercise] | None]]:
    for filename, path in paths.items():
        try:
            name, exercises = library.load(str(path))
        except (OSError, ValueError):
            yield filename, path.stem, None
        else:
            yield filename, name, exercises
