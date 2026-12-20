from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from garmin_train.models.exercise import Exercise

type Program = tuple[str, list[Exercise]]
type Exercises = list[Exercise]


@dataclass(frozen=True)
class DraftRow:
    name: str
    code: str
    rest: str
    sets: list[tuple[str, str]]


class ProgramExercise(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    sets: int = Field(gt=0)
    garmin: str | None = None
    rest_seconds: int | None = Field(default=None, ge=0)
    reps: list[object] | None = None
    weight_kg: list[object] | None = None


class ProgramFile(BaseModel):
    name: str = Field(pattern=r"\S")
    exercises: list[ProgramExercise] = Field(min_length=1)
