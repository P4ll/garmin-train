import io
import sys

import pytest
from web_helpers import make_client

import app
from garmin_train.repositories.garmin import GarminRepository


@pytest.fixture
def client(tmp_path):
    return make_client(tmp_path)


@pytest.fixture
def no_garmin(monkeypatch):
    def forbid_garmin(*_args):
        pytest.fail("Local pages must not open a Garmin session")

    monkeypatch.setattr(GarminRepository, "resume", forbid_garmin)


@pytest.fixture
def run_cli(capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("GARMIN_TRAIN_HOME", str(tmp_path))

    def run(*argv, answers=""):
        with monkeypatch.context() as context:
            context.setattr(sys, "stdin", io.StringIO(answers))
            code = app.main(list(map(str, argv)))
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return run
