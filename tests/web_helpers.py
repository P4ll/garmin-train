import re
from html import unescape

from fastapi.testclient import TestClient

from garmin_train.api.web import create_app
from garmin_train.bootstrap import build_workspace


def make_client(root):
    app = create_app(build_workspace(root))
    return TestClient(app, base_url="http://127.0.0.1", follow_redirects=False)


def field(page, name):
    match = re.search(rf'<input\b(?=[^>]*\bname="{re.escape(name)}")[^>]*\bvalue="([^"]*)"', page.text)
    assert match, f"Missing input {name} on {page.url.path} (HTTP {page.status_code})"
    return unescape(match[1])


def submit(client, path, **data):
    csrf = field(client.get("/"), "csrf")
    return client.post(path, data={"csrf": csrf, **data}, follow_redirects=True)
