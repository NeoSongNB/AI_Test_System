"""FastAPI transport for the Project B workbench and Collector."""

import asyncio
import json
import logging
import re
import threading
from contextlib import asynccontextmanager
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect

from . import api
from .database import PostgresOnlineStore, PostgresTraceStore, check_schema, pool
from .online_service import OnlineCenter
from .run_progress import TERMINAL, events_since
from .service import Backend
from .settings import ROOT, Settings, load_local_env
from .store import ApiError, invalid, missing
from .trace_api import IMPORT_LIMIT
from .trace_protocol import MAX_REQUEST_BYTES, collector_error, invalid_upload


LOGGER = logging.getLogger(__name__)
WEB_ROOT = ROOT / "examples" / "seven_dimensions" / "web" / "project-b"
ASSETS = {
    "/project-b/iteration.js": ("iteration.js", "text/javascript"),
    "/project-b/iteration.css": ("iteration.css", "text/css"),
    "/project-b/evaluator-center.js": ("evaluator-center.js", "text/javascript"),
    "/project-b/evaluator-center.css": ("evaluator-center.css", "text/css"),
    "/project-b/attribution.js": ("attribution.js", "text/javascript"),
    "/project-b/app.js": ("app.js", "text/javascript"),
    "/project-b/case-center.js": ("case-center.js", "text/javascript"),
    "/project-b/trace.js": ("trace.js", "text/javascript"),
    "/project-b/online.js": ("online.js", "text/javascript"),
    "/project-b/online.css": ("online.css", "text/css"),
    "/project-b/styles.css": ("styles.css", "text/css"),
}
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
                               "base-uri 'none'; form-action 'self'",
}


class WorkbenchServices:
    def __init__(self, settings):
        self.engine = pool(settings) if settings.database_url else None
        self.backend = None
        try:
            if self.engine is not None:
                self.check_database()
            traces = PostgresTraceStore(self.engine) if self.engine is not None else None
            online_store = PostgresOnlineStore(self.engine) if self.engine is not None else None
            self.backend = Backend(settings.data_dir, threading.Lock(), traces=traces)
            self.online = OnlineCenter(settings.data_dir, self.backend,
                                       retention=settings.online_retention_days, store=online_store)
        except BaseException:
            self.close_backend()
            raise

    def check_database(self):
        try:
            check_schema(self.engine)
        except (SQLAlchemyError, RuntimeError):
            raise ApiError(503, "DATABASE_UNAVAILABLE", "数据库不可用或尚未执行版本迁移。") from None

    def close_backend(self):
        try:
            if self.backend is not None:
                self.backend.close()
        finally:
            if self.engine is not None:
                self.engine.dispose()

    def close(self):
        try:
            self.online.close()
        finally:
            self.close_backend()


def verify_local_request(request, port):
    try:
        hosts = request.headers.getlist("host")
        if len(hosts) != 1:
            raise ValueError("Host")
        host = urlsplit("http://" + hosts[0])
        origins = request.headers.getlist("origin")
        if host.netloc not in {f"localhost:{port}", f"127.0.0.1:{port}"} or hosts[0] != host.netloc:
            raise ValueError("Host")
        if origins and origins != [f"http://{host.netloc}"]:
            raise ValueError("Origin")
    except ValueError:
        raise ApiError(403, "LOCAL_ONLY", "仅接受从当前本地工作台发出的请求。") from None


def is_collector(request):
    return request.method == "POST" and request.scope["path"] == "/api/v1/traces"


def error_response(request, error):
    payload = dict(error.body["error"])
    if is_collector(request):
        payload.pop("details", None)
        if error.status >= 500:
            payload = {"code": "SERVER_ERROR", "message": "Trace Collector could not commit the batch."}
    request.state.error_code = payload["code"]
    return JSONResponse({"error": payload, "request_id": request.state.request_id}, status_code=error.status)


async def read_payload(request, resource, timeout):
    upload = request.method == "POST" and resource in {"/traces", "/traces/import", "/traces/import/validate"}
    if upload:
        maximum = MAX_REQUEST_BYTES if resource == "/traces" else IMPORT_LIMIT
        too_large = collector_error(413, "REQUEST_TOO_LARGE", "Request exceeds the byte limit.")
        bad_length = invalid_upload()
        media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media != "application/json":
            raise collector_error(415, "UNSUPPORTED_MEDIA_TYPE", "Expected application/json.")
    else:
        maximum = api.MAX_BODY_BYTES
        too_large = ApiError(413, "BODY_TOO_LARGE", "请求体超过 1 MiB。")
        bad_length = ApiError(400, "INVALID_LENGTH", "请求长度无效。")

    lengths = request.headers.getlist("content-length")
    if len(lengths) > 1 or (lengths and not re.fullmatch(r"[0-9]{1,12}", lengths[0])):
        raise bad_length
    length = int(lengths[0]) if lengths else None
    if upload and (not length or request.headers.get("transfer-encoding")):
        raise bad_length
    if length is not None and length > maximum:
        raise too_large

    body = bytearray()

    async def receive():
        async for chunk in request.stream():
            if len(body) + len(chunk) > maximum:
                raise too_large
            body.extend(chunk)

    try:
        await asyncio.wait_for(receive(), timeout=timeout)
    except asyncio.TimeoutError:
        if upload:
            raise collector_error(408, "INVALID_REQUEST", "Request body timed out.") from None
        raise ApiError(408, "REQUEST_TIMEOUT", "读取请求体超时。") from None
    except ClientDisconnect:
        raise bad_length from None
    if length is not None and length != len(body):
        raise bad_length
    request.state.body_consumed = True
    return bytes(body)


async def drain_rejected_upload(request):
    """Let a client sending a small rejected body receive the HTTP status."""
    if getattr(request.state, "body_consumed", False) or request.headers.get("expect"):
        return
    lengths = request.headers.getlist("content-length")
    if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,7}", lengths[0]):
        return
    if not 0 < int(lengths[0]) <= api.MAX_BODY_BYTES:
        return

    async def drain():
        async for _ in request.stream():
            pass

    try:
        await asyncio.wait_for(drain(), timeout=0.2)
    except (asyncio.TimeoutError, ClientDisconnect, RuntimeError):
        pass


router = APIRouter(prefix="/api/v1")


@router.get("/runs/{run_id}/events")
async def run_events(request: Request, run_id: str):
    backend = request.app.state.services.backend
    first = await run_in_threadpool(backend.read_run_state, run_id)
    supplied = request.headers.getlist("last-event-id") or request.query_params.getlist("after") or ["0"]
    if len(supplied) != 1 or not re.fullmatch(r"[0-9]{1,16}", supplied[0]):
        raise invalid("事件游标须为非负整数。")
    after = int(supplied[0])
    if first["status"] in TERMINAL and not events_since(first, after):
        # A 204 tells EventSource to stop reconnecting after it has seen
        # the terminal event. A stale cursor still gets its replay or reset.
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    async def stream():
        cursor = after
        status = first
        heartbeat = monotonic() + 15
        yield "retry: 1000\n\n"
        while True:
            for update in events_since(status, cursor):
                cursor = update["event_id"]
                data = json.dumps(update, ensure_ascii=False, separators=(",", ":"))
                yield f"id: {cursor}\nevent: {update['type']}\ndata: {data}\n\n"
            if status["status"] in TERMINAL:
                return
            if monotonic() >= heartbeat:
                yield "event: heartbeat\ndata: {}\n\n"
                heartbeat = monotonic() + 15
            await asyncio.sleep(0.25)
            status = await run_in_threadpool(backend.read_run_state, run_id)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"})


@router.api_route("", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
@router.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
async def versioned_api(request: Request, path: str = ""):
    services = request.app.state.services
    resource = "/" + path if path else ""
    allowed = frozenset()
    if is_collector(request):
        allowed = frozenset(services.backend.trace_access.authenticate(request.headers))
    body = b""
    if request.method in {"POST", "PUT", "PATCH"}:
        body = await read_payload(request, resource, request.app.state.settings.http_body_timeout_seconds)
    query = request.scope["query_string"].decode("latin-1")
    status, payload = await run_in_threadpool(
        api.dispatch, services.backend, services.online, resource, query,
        api.ApiRequest(request.method, request.headers, body, allowed),
    )
    if isinstance(payload, bytes):
        return Response(payload, status_code=status, media_type="text/html")
    return JSONResponse(payload, status_code=status)


def create_app(settings=None, *, services=None, bound_port=None, announce=False):
    if settings is None:
        load_local_env()
        settings = Settings()

    @asynccontextmanager
    async def lifespan(app):
        app.state.services = services or await run_in_threadpool(WorkbenchServices, settings)
        try:
            if announce:
                print(f"Local: http://127.0.0.1:{settings.port}", flush=True)
            yield
        finally:
            if services is None:
                await run_in_threadpool(app.state.services.close)

    app = FastAPI(title="Project B", lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None, redirect_slashes=False)
    app.state.settings = settings

    @app.middleware("http")
    async def request_context(request, call_next):
        request.state.request_id = uuid4().hex
        started = monotonic()
        try:
            verify_local_request(request, bound_port or settings.port)
            response = await call_next(request)
        except ApiError as error:
            if request.method in {"POST", "PUT", "PATCH"}:
                await drain_rejected_upload(request)
            response = error_response(request, error)
        except SQLAlchemyError:
            response = error_response(request, ApiError(503, "DATABASE_UNAVAILABLE", "暂时无法读取或写入数据库。"))
        except Exception:
            response = error_response(request, ApiError(500, "INTERNAL_ERROR", "服务未能完成请求。",
                                                       {"error_id": request.state.request_id}))
        response.headers.update(SECURITY_HEADERS)
        response.headers["X-Request-ID"] = request.state.request_id
        if response.status_code >= 400:
            LOGGER.log(logging.ERROR if response.status_code >= 500 else logging.INFO,
                       "request_id=%s method=%s status=%d duration_ms=%d error_code=%s",
                       request.state.request_id, request.method, response.status_code,
                       (monotonic() - started) * 1000, getattr(request.state, "error_code", ""))
        return response

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        error = missing("页面或接口") if exc.status_code == 404 else ApiError(
            exc.status_code, "METHOD_NOT_ALLOWED", "该接口不支持此请求方法。")
        response = error_response(request, error)
        response.headers.update(exc.headers or {})
        return response

    @app.get("/health/live")
    async def live():
        return {"status": "live"}

    @app.get("/health/ready")
    async def ready(request: Request):
        managed = request.app.state.services
        await run_in_threadpool(managed.backend.ensure_open)
        if managed.engine is not None:
            await run_in_threadpool(managed.check_database)
        return {"status": "ready", "storage": "postgresql_centers" if managed.engine is not None else "local"}

    @app.get("/")
    @app.get("/project-b")
    @app.get("/project-b/")
    async def index():
        return FileResponse(WEB_ROOT / "index.html", media_type="text/html")

    @app.get("/project-b/{name}")
    async def static_asset(request: Request, name: str):
        asset = ASSETS.get(request.scope["path"])
        if asset is None:
            raise missing("页面")
        filename, media_type = asset
        return FileResponse(WEB_ROOT / filename, media_type=media_type)

    app.include_router(router)
    return app
