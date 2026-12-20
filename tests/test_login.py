from unittest.mock import patch

from garminconnect import Garmin

import app
from garmin_train.handlers.cli import workouts
from garmin_train.repository.garmin import garmin


def test_first_login_saves_and_next_launch_reuses_session(tmp_path, monkeypatch, run_cli, capsys):
    root = tmp_path / "creds"
    monkeypatch.setenv("GARMIN_TRAIN_HOME", str(root))
    first, resumed = Garmin("user@example.test", "password"), Garmin()

    def sign_in(*_, **__):
        first.client.di_token = "access-token"
        first.client.di_refresh_token = "refresh-token"
        first.client.di_client_id = "client-id"
        return None, None

    dump = first.client.dump

    def fail_first_save(_):
        first.client.dump = dump
        raise PermissionError("first save failed")

    monkeypatch.setattr(first.client, "login", sign_in)
    monkeypatch.setattr(first.client, "dump", fail_first_save)
    with (
        patch.object(garmin, "Garmin", side_effect=[first, resumed]),
        patch.object(Garmin, "_load_profile_and_settings"),
        patch.object(Garmin, "get_activities", return_value=[]),
    ):
        with (
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input", return_value="user@example.test"),
            patch.object(workouts, "getpass", return_value="password"),
        ):
            assert app.main(["--lang", "en", "activities"]) == 0
        first_output = capsys.readouterr()
        assert root.stat().st_mode & 0o077 == 0

        # The next launch has neither a terminal nor credentials to supply.
        code, out, err = run_cli("--lang", "en", "activities")
        assert code == 0, err
        assert resumed.client.di_refresh_token == "refresh-token"

    for stdout, stderr in (first_output, (out, err)):
        assert "No strength workouts found." in stdout
        assert "access-token" not in stdout + stderr
        assert "refresh-token" not in stdout + stderr
