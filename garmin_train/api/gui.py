from socket import create_server

import click
import uvicorn
from fastapi.responses import PlainTextResponse

from garmin_train.api.web import create_app
from garmin_train.i18n import tr
from garmin_train.services.workspace import Workspace


def serve(workspace: Workspace, port: int, *, open_browser: bool = False) -> None:
    app = create_app(workspace)
    server = uvicorn.Server(uvicorn.Config(app, proxy_headers=False, access_log=False, log_level="warning"))
    with create_server(("127.0.0.1", port)) as listener:
        url = f"http://127.0.0.1:{port}/"
        click.echo(tr("Open {url} in your browser. Press Ctrl+C to stop.", url=url))
        if open_browser:
            import webbrowser

            @app.post("/stop", response_class=PlainTextResponse)
            def stop() -> str:
                server.should_exit = True
                return "Сервер остановлен. Можно закрыть вкладку."

            app.state.templates.env.globals["can_stop"] = True
            webbrowser.open(url)
        server.run(sockets=[listener])
