import os
import re
import tomllib
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from garmin_train.domain import programs
from garmin_train.errors import ConflictError, InputError, StorageError
from garmin_train.repository import files
from garmin_train.repository.constants import storage


def parse_program(data: Mapping[str, object], root: Path) -> tuple[str, list[programs.Exercise]]:
    catalog = files.exercise_catalog()
    name, exercises, keys = programs.parse_toml_program(data, catalog)
    if keys:
        exercises = programs.resolve_codes(exercises, keys, files.read_aliases(root), catalog)
    return name, exercises


def load_versioned_program(path: Path, root: Path) -> tuple[str, list[programs.Exercise], str]:
    data = path.read_bytes()
    name, exercises = parse_program(tomllib.loads(data.decode("utf-8")), root)
    return name, exercises, sha256(data).hexdigest()


def load_program(path: Path, root: Path) -> tuple[str, list[programs.Exercise]]:
    return parse_program(files.read_toml(path), root)


def program_reference(root: Path, reference: str, *, from_config: bool = False) -> str:
    if not isinstance(reference, str) or not reference.strip():
        raise InputError("A calendar program must be a saved name or a .txt/.toml path.")
    path = Path(reference)
    if path.suffix.lower() in (".txt", ".toml"):
        path = path.expanduser()
        if not path.is_absolute() and (from_config or not path.is_file()):
            path = root / path
        return str(path.absolute())
    return reference

def read_program_source(root: Path, reference: str) -> str | tuple[str, list[programs.Exercise]]:
    path = Path(reference)
    match path.suffix.lower():
        case ".txt":
            return files.read_text_program(path)
        case ".toml":
            return load_program(path, root)
        case _:
            return files.read_saved_program(reference)


def load_counted_program(root: Path, reference: str) -> tuple[str, list[programs.Exercise]]:
    source = read_program_source(root, reference)
    if not isinstance(source, str):
        return source
    name, exercises, numbered = programs.parse_text_program(
        source,
        programs.program_name(reference),
        files.read_aliases(root),
        files.exercise_catalog(),
    )
    if numbered is not None:
        raise InputError("The coach needs a program with set counts, not recorded set numbers.")
    programs.require_set_counts(exercises)
    return name, exercises


def convert_program(root: Path, source: Path, destination: Path) -> None:
    match source.suffix.lower(), destination.suffix.lower():
        case ".txt", ".toml":
            text = files.read_text_program(source)
            name, exercises, numbered = programs.parse_text_program(
                text,
                source.stem,
                files.read_aliases(root),
                files.exercise_catalog(),
            )
            output = programs.format_toml(name, programs.ordered_exercises(exercises, numbered))
        case ".toml", ".txt":
            output = programs.format_text(*load_program(source, root))
        case _:
            raise InputError("Use a .txt source and .toml destination, or vice versa.")
    try:
        files.write_program(destination, output)
    except FileExistsError as exc:
        raise ConflictError("The destination already exists: {path}", path=destination) from exc
    except OSError as exc:
        raise StorageError("Could not save {path}. Check free space and permissions.", path=destination) from exc


def _directory(root: Path) -> Path | None:
    path = root.resolve() / "programs"
    if path.is_symlink() or path == storage.PROGRAMS_DIR.resolve():
        return None
    return path


def user_programs(root: Path) -> dict[str, Path]:
    directory = _directory(root)
    if directory is None or not directory.is_dir():
        return {}
    reserved = {name.casefold() for name in files.program_template_paths()}
    return {
        path.name: path
        for path in sorted(directory.iterdir())
        if storage.USER_PROGRAM_FILENAME.fullmatch(path.name)
        and path.name.casefold() not in reserved
        and not path.is_symlink()
        and path.is_file()
    }


def _new_path(directory: Path, name: str) -> Path:
    stem = re.sub(r"[^a-zа-яё0-9_-]+", "-", name.casefold()).strip("_-")[:64] or "program"
    if re.fullmatch(r"con|prn|aux|nul|(?:com|lpt)[0-9]", stem):
        stem = f"program-{stem}"
    occupied = {path.name.casefold() for path in directory.iterdir()}
    occupied.update(f"{path.stem.casefold()}.toml" for path in files.program_template_paths().values())
    filename = f"{stem}.toml"
    number = 2
    while filename in occupied:
        suffix = f"-{number}"
        filename = f"{stem[: 64 - len(suffix)]}{suffix}.toml"
        number += 1
    return directory / filename


def save_program(
    root: Path, filename: str | None, version: str | None, name: str, exercises: list[programs.Exercise],
) -> str | None:
    text = programs.format_toml(name, exercises)
    with files.file_lock(root / ".programs.lock"):
        if (directory := _directory(root)) is None:
            raise OSError("Папка программ должна находиться в локальном хранилище.")
        directory.mkdir(mode=0o700, exist_ok=True)
        if not filename:
            new_path = _new_path(directory, name)
            files.write_program(new_path, text)
            return new_path.name
        path = user_programs(root).get(filename)
        if path is None or sha256(path.read_bytes()).hexdigest() != version:
            return None
        temporary = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as file:
                temporary = Path(file.name)
                file.write(text)
                file.flush()
                os.fsync(file.fileno())
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return filename
