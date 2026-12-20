import io
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
import requests
from cryptography.hazmat.primitives.asymmetric import rsa
from openai_helpers import OpenAIService
from web_helpers import make_client

import app
from garmin_train.bootstrap import build_workspace
from garmin_train.repository import chatgpt
from garmin_train.repository.calendar import Calendar
from garmin_train.repository.garmin import GarminRepository


@pytest.fixture
def calendar(tmp_path):
    return Calendar(tmp_path)


@pytest.fixture
def library(tmp_path):
    return build_workspace(tmp_path).library


@pytest.fixture
def journal(tmp_path):
    return build_workspace(tmp_path).journal


@pytest.fixture
def client(tmp_path):
    return make_client(tmp_path)


@pytest.fixture
def no_garmin(monkeypatch):
    def forbid_garmin(*_args):
        pytest.fail("Local operations must not open a Garmin session")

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


@pytest.fixture(scope="session")
def signing_keys():
    return tuple(rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))


@pytest.fixture
def openai(monkeypatch, signing_keys):
    with ThreadPoolExecutor(max_workers=1) as executor:
        service = OpenAIService(signing_keys, executor)
        monkeypatch.setattr(
            requests.Session, "request", lambda session, *args, **kw: service.request(session, *args, **kw)
        )
        monkeypatch.setattr("webbrowser.open", service.open)
        yield service
        for visit in service.visits:
            assert b"Return to garmin-train" in visit.result()
        assert not service.exchange


@pytest.fixture
def signed_in(tmp_path, openai):
    openai.authorization()
    chatgpt.login(tmp_path)
    return openai
