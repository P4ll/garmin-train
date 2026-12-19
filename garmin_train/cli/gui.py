from typing import cast

import click
from werkzeug.serving import ThreadedWSGIServer, make_server

from garmin_train.application.workspace import Workspace
from garmin_train.i18n import tr
from garmin_train.web import create_app


def serve(workspace: Workspace, port: int, *, open_browser: bool = False) -> None:
    app = create_app(workspace)
    with cast(ThreadedWSGIServer, make_server("127.0.0.1", port, app, threaded=True)) as server:
        server.daemon_threads = False  # Finish in-flight Garmin writes on shutdown.
        url = f"http://127.0.0.1:{port}/"
        click.echo(tr("Open {url} in your browser. Press Ctrl+C to stop.", url=url))
        if open_browser:
            import webbrowser

            @app.post("/stop")
            def stop() -> str:
                server.shutdown()
                return "Сервер остановлен. Можно закрыть вкладку."

            app.jinja_env.globals["can_stop"] = True
            webbrowser.open(url)
        server.serve_forever()
