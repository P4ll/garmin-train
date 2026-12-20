from datetime import date
from typing import Self

from pydantic import BaseModel, model_validator

from garmin_train.models.activity import ActivityId, ActivityState
from garmin_train.models.workout import WorkoutLog


class Backup(BaseModel):
    activity_id: ActivityId
    before: ActivityState
    after: ActivityState
    prior: WorkoutLog | None
    revision: str | None = None

    @model_validator(mode="after")
    def check_records(self) -> Self:
        for state in (self.before, self.after):
            if state["sets"].get("activityId", self.activity_id) != self.activity_id:
                raise ValueError("Mismatched activity ID")
        prior = self.prior
        if prior is None:
            return self
        if prior["activity_id"] != self.activity_id or "program" not in prior:
            raise ValueError("Invalid workout log")
        date.fromisoformat(prior["date"])
        for number, name, *values in prior["sets"]:
            if not isinstance(number, int) or not isinstance(name, str) or len(values) != 3 or any(
                isinstance(value, str) for value in values
            ):
                raise ValueError("Invalid workout log row")
        if "label_keys" in prior:
            keys = prior["label_keys"]
            if len(keys) != len(prior["sets"]) or any(key is not None and len(key) != 4 for key in keys):
                raise ValueError("Invalid workout log labels")
        return self
