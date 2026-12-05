from unittest.mock import patch

from garminconnect import Garmin

from garmin_train import handlers
from garmin_train.repositories import garmin


def test_first_login_saves_and_next_launch_reuses_session(tmp_path):
    root = tmp_path / "creds"
    first, resumed = Garmin("user@example.test", "password"), Garmin()

    def sign_in(*_, **__):
        first.client.di_token = "access-token"
        first.client.di_refresh_token = "refresh-token"
        first.client.di_client_id = "client-id"
        return None, None

    dump = first.client.dump

    def persist(path):
        if save.call_count == 1:
            raise PermissionError("first save failed")
        dump(path)

    with (
        patch.object(first.client, "login", side_effect=sign_in) as login,
        patch.object(first.client, "dump", side_effect=persist) as save,
        patch.object(first, "_load_profile_and_settings"),
        patch.object(garmin, "Garmin", return_value=first),
        patch("sys.stdin.isatty", return_value=True),
        patch("builtins.input", return_value="user@example.test"),
        patch.object(handlers, "getpass", return_value="password"),
    ):
        handlers._connect(root)
    login.assert_called_once()
    assert root.stat().st_mode & 0o077 == 0

    with (
        patch.object(resumed, "_load_profile_and_settings"),
        patch.object(garmin, "Garmin", return_value=resumed),
        patch("sys.stdin.isatty", return_value=False),
        patch("builtins.input", side_effect=AssertionError("Resuming a session prompted for credentials")),
    ):
        handlers._connect(root)
    assert resumed.client.di_refresh_token == "refresh-token"
