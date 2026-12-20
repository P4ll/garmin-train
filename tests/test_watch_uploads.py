from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Event
from unittest.mock import Mock

import pytest
from web_helpers import field, make_client, submit

from garmin_train.models.calendar import week_start
from garmin_train.repository.garmin.garmin import GarminRepository
from garmin_train.services.planning import calendar as planning


@pytest.fixture
def watch(tmp_path, calendar, client, monkeypatch, library):
    today = date.today()
    planning.save_week(calendar, library, week_start(today), {today: "back"})
    api = Mock()
    monkeypatch.setattr(GarminRepository, "resume", lambda _: GarminRepository(api))
    form = {"version": field(client.get("/gym"), "version"), "confirm": "yes"}
    return api, form


def test_simultaneous_uploads_and_restart_create_only_one_workout(client, tmp_path, watch):
    api, form = watch
    started, release = Event(), Event()

    def upload(payload):
        started.set()
        assert release.wait(5)
        return {"workoutId": 72}

    api.upload_workout.side_effect = upload
    other = make_client(tmp_path)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(submit, client, "/gym", **form)
        try:
            assert started.wait(5)
            second = submit(other, "/gym", **form)
            assert second.status_code == 409
            assert "уже выполняется" in second.text
        finally:
            release.set()
        assert first.result().status_code == 200
    restarted = make_client(tmp_path)
    assert submit(restarted, "/gym", **form).status_code == 409
    assert "Программа 72 уже создана" in restarted.get("/gym").text
    api.upload_workout.assert_called_once()
    api.push_workout_to_device.assert_called_once_with(72)


def test_unknown_upload_needs_explicit_retry_and_stale_retry_is_rejected(client, watch):
    api, form = watch
    api.upload_workout.side_effect = [{}, {}, {"workoutId": 84}]
    assert submit(client, "/gym", **form).status_code == 502
    assert submit(client, "/gym", **form).status_code == 409
    retry = field(client.get("/gym"), "retry")
    assert submit(client, "/gym", **form, retry=retry).status_code == 502
    assert submit(client, "/gym", **form, retry=retry).status_code == 409
    assert submit(client, "/gym", **form, retry=field(client.get("/gym"), "retry")).status_code == 200
    api.push_workout_to_device.assert_called_once_with(84)
