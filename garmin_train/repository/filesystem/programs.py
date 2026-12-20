import os
import re
import tomllib
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from garmin_train.errors import InputError
from garmin_train.repository.constants import storage
from garmin_train.repository.filesystem import files


def read_versioned_program(path: Path) -> tuple[dict[str, object], str]:
    data = path.read_bytes()
    return tomllib.loads(data.decode("utf-8")), sha256(data).hexdigest()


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


def read_program_source(reference: str) -> str | dict[str, object]:
    path = Path(reference)
    match path.suffix.lower():
        case ".txt":
            return files.read_text_program(path)
        case ".toml":
            return files.read_toml(path)
        case _:
            return files.read_saved_program(reference)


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
    root: Path, filename: str | None, version: str | None, name: str, text: str,
) -> str | None:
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
