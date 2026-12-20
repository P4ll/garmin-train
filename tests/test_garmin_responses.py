from copy import deepcopy
from unittest.mock import Mock

import pytest

from garmin_train.errors import UpstreamError
from garmin_train.repository.garmin.garmin import GarminRepository


def test_measurement_edit_round_trips_garmin_extensions_without_inserting_defaults():
    original = {
        "activityId": 42,
        "device": {"firmware": "12"},
        "exerciseSets": [{
            "setType": "ACTIVE", "weight": 15000, "startTime": "2026-12-02T12:01:00.0Z",
            "extensions": {"laps": [1, 2]}, "exercises": [{"name": None, "source": "watch"}],
        }],
    }
    api = Mock()
    api.get_activity_exercise_sets.return_value = deepcopy(original)
    repository = GarminRepository(api)
    sets = repository.read_exercise_sets(42)
    sets["exerciseSets"][0]["weight"] = 20000
    repository.save_sets(42, sets)
    original["exerciseSets"][0]["weight"] = 20000
    api.set_activity_exercise_sets.assert_called_once_with(42, original)


@pytest.mark.parametrize("bad", [{"description": ["private"]}, {"summaryDTO": "private"}, {"activityTypeDTO": 1}])
def test_malformed_activity_is_rejected_before_loading_sets(bad):
    api = Mock()
    api.get_activity.return_value = {
        "activityTypeDTO": {"typeKey": "strength_training"}, "startTimeLocal": "2026-12-02T12:00:00",
    } | bad
    with pytest.raises(UpstreamError, match="Garmin returned invalid workout data") as error:
        GarminRepository(api).read_activity(42)
    assert "private" not in str(error.value)
    api.get_activity_exercise_sets.assert_not_called()
