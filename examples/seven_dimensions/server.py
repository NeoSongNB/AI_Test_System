"""Run the loopback evaluation workbench using Uvicorn."""

import argparse
import socket
import sys
from pathlib import Path

import uvicorn


PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from project_b.settings import Settings, load_local_env
from project_b.web import WorkbenchServices, create_app


class WorkbenchServer:
    """Ephemeral-port server used by local integration tests and the demo."""

    def __init__(self, port, settings):
        self.socket = socket.socket()
        try:
            self.socket.bind(("127.0.0.1", port))
            self.socket.listen()
            self.server_port = self.socket.getsockname()[1]
            self.services = WorkbenchServices(settings)
        except BaseException:
            self.socket.close()
            raise
        self.project_b, self.online = self.services.backend, self.services.online
        app = create_app(settings, services=self.services, bound_port=self.server_port)
        self.uvicorn = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))

    def serve_forever(self, poll_interval=0.3):
        self.uvicorn.run(sockets=[self.socket])

    def shutdown(self):
        self.uvicorn.should_exit = True

    def server_close(self):
        self.socket.close()
        self.services.close()


def create_server(host="127.0.0.1", port=8765, project_b_data=None):
    if host != "127.0.0.1":
        raise ValueError("工作台仅允许绑定127.0.0.1。")
    settings = Settings(**({"data_dir": project_b_data} if project_b_data is not None else {}))
    return WorkbenchServer(port, settings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=argparse.SUPPRESS)
    parser.add_argument("--project-b-data", type=Path, dest="data_dir", default=argparse.SUPPRESS,
                        help="Directory owned by this process for Project B runs and rule versions")
    args = parser.parse_args()
    load_local_env()
    values = vars(args)
    if values.get("port") == 0:
        values.pop("port")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            run_app(Settings(port=listener.getsockname()[1], **values), listener)
    else:
        run_app(Settings(**values))


def run_app(settings, listener=None):
    app = create_app(settings, announce=True)
    config = uvicorn.Config(app, host="127.0.0.1", port=settings.port,
                            log_level=settings.log_level, access_log=False)
    server = uvicorn.Server(config)
    server.run(sockets=[listener] if listener is not None else None)
    if not server.started:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
