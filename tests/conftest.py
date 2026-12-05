import io
import sys

import pytest

import app


@pytest.fixture
def run_cli(capsys, monkeypatch):
    def run(*argv, answers=""):
        with monkeypatch.context() as context:
            context.setattr(sys, "stdin", io.StringIO(answers))
            code = app.main(list(map(str, argv)))
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return run
