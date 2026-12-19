import re
from html import unescape

from garmin_train.api.web import create_app
from garmin_train.bootstrap import build_workspace


def make_client(root):
    app = create_app(build_workspace(root))
    app.config.update(TESTING=True, SERVER_NAME="127.0.0.1")
    return app.test_client()


def field(page, name):
    match = re.search(rf'<input\b(?=[^>]*\bname="{re.escape(name)}")[^>]*\bvalue="([^"]*)"', page.text)
    assert match, f"Missing input {name} on {page.request.path} (HTTP {page.status_code})"
    return unescape(match[1])


def submit(client, path, **data):
    csrf = field(client.get("/"), "csrf")
    return client.post(path, data={"csrf": csrf, **data}, follow_redirects=True)
