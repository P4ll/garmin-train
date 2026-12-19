from garmin_helpers import GarminReads, activity
from garminconnect import GarminConnectConnectionError

from garmin_train.repositories import files
from garmin_train.repositories.garmin import GarminRepository


def test_sync_keeps_successful_workouts_and_reports_partial_failure(run_cli, tmp_path, monkeypatch):
    day = "2026-12-01"
    page = [activity(ident, f"{day}T10:00:00") for ident in (41, 42, 43)]
    api = GarminReads(
        {
            41: {
                "exerciseSets": [
                    {"messageIndex": 0, "setType": "ACTIVE", "repetitionCount": 8, "weight": 60000}
                ]
            },
            42: {"exerciseSets": None},
            43: GarminConnectConnectionError("https://example.test/?token=signed-url-secret"),
        },
        pages={0: page, 3: []},
    )
    monkeypatch.setattr(GarminRepository, "resume", lambda _: api.repository)

    code, out, err = run_cli("--lang", "ru", "sync", day, day)

    assert code == 1
    assert "с рабочими подходами — 1" in out
    assert "42: ValueError: Не удалось сохранить подходы" in err
    assert "43: GarminConnectConnectionError:" in err
    assert "signed-url-secret" not in out + err
    assert files.read_workout(tmp_path, 41)["sets"][0][2:4] == [8, 60]
    assert files.read_workout(tmp_path, 42) is None
    assert files.read_workout(tmp_path, 43) is None
