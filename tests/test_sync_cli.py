from unittest.mock import patch

from garmin_train.repositories import files


class GarminHistory:
    def strength_activity_page(self, start, end, offset):
        if offset:
            return []
        return [
            {"activityId": item, "activityType": {"typeKey": "strength_training"},
             "startTimeLocal": "2026-12-01T10:00:00", "activityName": "Push Day"}
            for item in (41, 42)
        ]

    def read_exercise_sets(self, activity_id):
        if activity_id == 42:
            return {"exerciseSets": None}
        return {"exerciseSets": [{"messageIndex": 0, "setType": "ACTIVE", "repetitionCount": 8, "weight": 60000}]}

    def read_activity_description(self, activity_id):
        return ""


def test_sync_keeps_successful_workouts_and_reports_partial_failure(run_cli, tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_TRAIN_HOME", str(tmp_path))
    with patch("garmin_train.handlers.GarminRepository.resume", return_value=GarminHistory()):
        code, out, err = run_cli("--lang", "ru", "sync", "2026-12-01", "2026-12-01")

    assert code == 1
    assert "с рабочими подходами — 1" in out
    assert "42: ValueError: Не удалось сохранить подходы" in err
    assert files.read_workout(tmp_path, 41)["sets"][0][2:4] == [8, 60]
    assert files.read_workout(tmp_path, 42) is None
