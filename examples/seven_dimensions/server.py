"""Serve the localhost evaluation workbench and its versioned API."""

import argparse
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit


PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from project_b.api import dispatch
from project_b.judge import load_local_env
from project_b.service import Backend
from project_b.online_service import OnlineCenter


WEB_ROOT = Path(__file__).with_name("web") / "project-b"
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/project-b": ("index.html", "text/html; charset=utf-8"),
    "/project-b/": ("index.html", "text/html; charset=utf-8"),
    "/project-b/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/project-b/case-center.js": ("case-center.js", "text/javascript; charset=utf-8"),
    "/project-b/trace.js": ("trace.js", "text/javascript; charset=utf-8"),
    "/project-b/online.js": ("online.js", "text/javascript; charset=utf-8"),
    "/project-b/online.css": ("online.css", "text/css; charset=utf-8"),
    "/project-b/styles.css": ("styles.css", "text/css; charset=utf-8"),
}


class WorkbenchHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # The workbench is local; avoid logging user conversations or request bodies.
        return

    def _send(self, status, body, content_type="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(body)

    def _local_request(self):
        try:
            host = urlsplit("http://" + self.headers.get("Host", ""))
            valid = (host.hostname in ("127.0.0.1", "localhost")
                     and host.port == self.server.server_port and not host.username
                     and not host.password and host.path == "" and not host.query and not host.fragment)
            origin = self.headers.get("Origin")
            if origin:
                source = urlsplit(origin)
                valid = valid and (source.scheme == "http" and source.hostname == host.hostname
                                   and source.port == self.server.server_port and not source.username
                                   and not source.password and source.path == ""
                                   and not source.query and not source.fragment)
            if valid:
                return True
        except ValueError:
            pass
        self._send(403, {"error": {"code": "LOCAL_ONLY", "message": "仅接受从当前本地工作台发出的请求。",
                                   "details": {}}})
        return False

    def do_GET(self):
        self.handle_request()

    def do_POST(self):
        self.handle_request()

    def do_PUT(self):
        self.handle_request()

    def do_PATCH(self):
        self.handle_request()

    def do_DELETE(self):
        self.handle_request()

    def handle_request(self):
        if not self._local_request():
            return
        path = unquote(urlsplit(self.path).path)
        if path == "/api/v1" or path.startswith("/api/v1/"):
            dispatch(self, path)
            return
        if self.command == "GET" and path in ASSETS:
            filename, mime = ASSETS[path]
            self._send(200, (WEB_ROOT / filename).read_bytes(), mime)
            return
        self._send(404, {"error": {"code": "NOT_FOUND", "message": "页面或接口不存在。", "details": {}}})


class WorkbenchServer(ThreadingHTTPServer):
    daemon_threads = True
    project_b = None
    online = None

    def server_close(self):
        super().server_close()
        if self.online is not None:
            self.online.close()
        if self.project_b is not None:
            self.project_b.close()


def create_server(host="127.0.0.1", port=8765, project_b_data=None):
    if host != "127.0.0.1":
        raise ValueError("工作台仅允许绑定127.0.0.1。")
    root = project_b_data if project_b_data is not None else PROJECT_ROOT / "reports" / "project_b"
    server = WorkbenchServer((host, port), WorkbenchHandler)
    try:
        server.project_b = Backend(root, threading.Lock())
        server.online = OnlineCenter(Path(root), server.project_b)
    except Exception:
        server.server_close()
        raise
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--project-b-data", type=Path, default=PROJECT_ROOT / "reports" / "project_b",
                        help="Directory owned by this process for Project B runs and rule versions")
    args = parser.parse_args()
    load_local_env()
    with create_server(port=args.port, project_b_data=args.project_b_data) as server:
        print(f"Local: http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever(poll_interval=0.3)
        except KeyboardInterrupt:
            print("\n工作台已停止。", flush=True)


if __name__ == "__main__":
    main()
