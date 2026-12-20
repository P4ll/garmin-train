from collections.abc import Mapping
from dataclasses import dataclass

type ExerciseCode = tuple[str, str | None]
type Catalog = Mapping[str, Mapping[str, str]]
type CatalogRow = tuple[str, str, str, str, str, str, str]
type Measurements = dict[str, int | None]


@dataclass(frozen=True)
class Exercise:
    name: str
    count: int | None
    code: ExerciseCode | None
    measurements: tuple[Measurements, ...] | None = None
    rest_seconds: int | None = None
