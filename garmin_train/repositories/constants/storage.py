import re
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[3]
CATALOG_PATH = PROJECT_DIR / "exercises.tsv"
PROGRAMS_DIR = PROJECT_DIR / "programs"
USER_PROGRAM_FILENAME = re.compile(r"[a-zа-яё0-9][a-zа-яё0-9_-]{0,63}\.toml")
