from unittest.mock import Mock

import pytest
from garminconnect import GarminConnectConnectionError
from web_helpers import submit

from garmin_train.repository.constants.garmin import TOKEN_FILE


def test_web_storage_error_does_not_reveal_local_paths(client, tmp_path):
    preferences = tmp_path / "preferences.json"
    preferences.mkdir()

    response = submit(client, "/settings", theme="dark")

    assert response.status_code == 503
    assert "Не удалось открыть локальные данные" in response.text
    assert str(tmp_path) not in response.text
    assert preferences.is_dir()


@pytest.mark.parametrize(("args", "message"), [
    ((), "Error: Could not connect to Garmin."),
    (("--lang", "ru"), "Ошибка: Не удалось подключиться к Garmin."),
])
def test_cli_localizes_garmin_failure_without_revealing_response(run_cli, tmp_path, monkeypatch, args, message):
    token = tmp_path / TOKEN_FILE
    token.parent.mkdir()
    token.touch()
    sdk = Mock()
    sdk.login.side_effect = GarminConnectConnectionError("https://example.invalid/?token=private\x1b[31m")
    monkeypatch.setattr("garmin_train.repository.garmin.garmin.Garmin", lambda: sdk)

    code, out, err = run_cli(*args, "activities")

    assert code == 1
    assert not out
    assert message in err
    assert "private" not in err
    assert "\x1b" not in err
