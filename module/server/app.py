# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hmac
import mimetypes
import os
import subprocess
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette import status
from starlette.responses import JSONResponse, RedirectResponse
from starlette.staticfiles import StaticFiles

from module.logger import logger
from module.server.main_manager import mm
from module.server.role_routes import router as role_router
from module.server.script_router import script_app
from module.server.setting import State

# Ensure JS/CSS MIME types are registered consistently across minimal containers and Windows.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")

_TOKEN_EXEMPT_PATHS = frozenset({"/healthz", "/test"})
_DEFAULT_MAX_BODY_BYTES = 1024 * 1024  # 1 MiB


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def _max_body_bytes() -> int:
    raw = os.environ.get("OAS_MAX_BODY_BYTES", "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return _DEFAULT_MAX_BODY_BYTES


class InternalTokenMiddleware:
    """Optional zero-trust shared-token gate for both HTTP and WebSocket scopes."""

    def __init__(self, app, *, token_getter=None):
        self.app = app
        self._token_getter = token_getter or (lambda: os.environ.get("ENGINE_INTERNAL_TOKEN", "").strip())

    async def __call__(self, scope, receive, send):
        scope_type = scope.get("type")
        if scope_type not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        expected = self._token_getter()
        if not expected:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if scope_type == "http" and path in _TOKEN_EXEMPT_PATHS:
            await self.app(scope, receive, send)
            return

        provided = b""
        for k, v in scope.get("headers", ()):
            if k.lower() == b"x-engine-token":
                provided = v
                break

        if not hmac.compare_digest(provided.decode("latin-1"), expected):
            if scope_type == "websocket":
                await send({"type": "websocket.close", "code": 4401})
                return
            resp = JSONResponse(
                status_code=status.HTTP_401_UNAUTHORIZED,
                content={"detail": "未授权访问"},
                headers={"Cache-Control": "no-store"},
            )
            await resp(scope, receive, send)
            return

        await self.app(scope, receive, send)


class _BodyTooLargeError(Exception):
    pass


class MaxBodySizeMiddleware:
    """Enforce a hard byte limit on HTTP request bodies (Content-Length and chunked streams)."""

    def __init__(self, app, *, max_bytes: int | None = None):
        self.app = app
        self.max_bytes = max_bytes if max_bytes is not None else _max_body_bytes()

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        for k, v in scope.get("headers", ()):
            if k.lower() == b"content-length":
                try:
                    content_len = int(v.decode("ascii").strip())
                except ValueError:
                    resp = JSONResponse(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        content={"detail": "请求头 Content-Length 无效"},
                    )
                    await resp(scope, receive, send)
                    return
                if content_len > self.max_bytes:
                    resp = JSONResponse(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        content={"detail": "请求内容过大"},
                    )
                    await resp(scope, receive, send)
                    return
                break

        received = 0
        response_started = False

        async def guarded_receive():
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                body = message.get("body") or b""
                received += len(body)
                if received > self.max_bytes:
                    raise _BodyTooLargeError()
            return message

        async def tracking_send(message):
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, guarded_receive, tracking_send)
        except _BodyTooLargeError:
            if not response_started:
                resp = JSONResponse(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    content={"detail": "请求内容过大"},
                )
                await resp(scope, receive, send)


class NoCacheStaticFiles(StaticFiles):
    """
    静态资源响应加 Cache-Control: no-cache：
    浏览器仍可缓存，但每次都携带 ETag 回源校验，未变更返回 304。
    StaticFiles 默认不下发 Cache-Control，Edge 等按启发式缓存旧 JS，
    前端更新后页面会继续执行旧脚本（表现为控件读不到数据/点了没反应）。
    """

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


async def _supervise_dispatcher(target_app: FastAPI) -> None:
    """Supervise the role_dispatcher subprocess with exponential backoff on unexpected exit."""
    failures = 0
    started_at = getattr(target_app.state, "dispatcher_started_at", time.monotonic())
    while not getattr(target_app.state, "shutting_down", False):
        await asyncio.sleep(2.0)
        if getattr(target_app.state, "shutting_down", False):
            return
        proc = getattr(target_app.state, "role_dispatcher", None)
        if proc is not None and proc.poll() is None:
            if failures and (time.monotonic() - started_at) >= 60.0:
                failures = 0
            continue

        code = proc.returncode if proc is not None else None
        failures += 1
        delay = min(60.0, float(2 ** min(failures - 1, 6)))
        logger.error(
            f"role_dispatcher exited unexpectedly (code={code}); restarting in {delay:.0f}s (attempt {failures})"
        )
        await asyncio.sleep(delay)
        if getattr(target_app.state, "shutting_down", False):
            return
        try:
            target_app.state.role_dispatcher = subprocess.Popen(
                [sys.executable, "-m", "module.role_dispatcher"]
            )
            started_at = time.monotonic()
            target_app.state.dispatcher_started_at = started_at
            logger.info(f"role_dispatcher restarted (pid={target_app.state.role_dispatcher.pid})")
        except Exception as exc:
            logger.error(f"Failed to restart role_dispatcher: {exc}")


async def _supervise_daily_digest(target_app: FastAPI) -> None:
    """Periodically check Asia/Shanghai schedule and dispatch the daily digest email."""
    while not getattr(target_app.state, "shutting_down", False):
        try:
            await asyncio.sleep(30.0)
        except asyncio.CancelledError:
            return
        if getattr(target_app.state, "shutting_down", False):
            return
        try:
            from module import role_notify

            state = await asyncio.to_thread(role_notify.get_daily_digest_schedule_state)
            if state.get("due"):
                res = await asyncio.to_thread(
                    role_notify.send_daily_digest,
                    date=state.get("date", ""),
                    sync=True,
                )
                if res.get("sent"):
                    logger.info(f"每日汇总日报已发送 ({res.get('date')})")
                elif res.get("reason") not in ("already_sent_or_cooldown", "disabled", "unconfigured"):
                    logger.warning(f"每日汇总日报未发送: {res}")
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning(f"daily_digest supervisor error: {type(exc).__name__}: {exc}")


def _supervise_ocr_server(
    target_app: FastAPI,
    *,
    stop_event: threading.Event | None = None,
    interval: float = 15.0,
) -> None:
    """Supervise the local OCR RPC server process with exponential backoff when StartOcrServer=True."""
    ev = stop_event or getattr(target_app.state, "ocr_supervisor_stop", None) or threading.Event()
    failures = 0
    started_at = time.monotonic()

    while not getattr(target_app.state, "shutting_down", False) and not ev.is_set():
        if ev.wait(timeout=interval):
            return
        if getattr(target_app.state, "shutting_down", False) or ev.is_set():
            return
        try:
            deploy_cfg = getattr(State, "deploy_config", None)
            start_enabled = bool(getattr(deploy_cfg, "StartOcrServer", False))
        except Exception:
            start_enabled = False
        if not start_enabled:
            continue

        try:
            from module.ocr import rpc as ocr_rpc

            status_info = ocr_rpc.ocr_server_status()
        except Exception as exc:
            logger.warning(f"ocr_server status check failed: {exc}")
            continue

        if status_info.get("alive"):
            if failures and (time.monotonic() - started_at) >= 60.0:
                failures = 0
            continue

        failures += 1
        delay = min(60.0, float(2 ** min(failures - 1, 6)))
        logger.error(
            f"ocr_server is not alive; restarting in {delay:.0f}s (attempt {failures})"
        )
        if ev.wait(timeout=delay):
            return
        if getattr(target_app.state, "shutting_down", False) or ev.is_set():
            return
        try:
            ok = ocr_rpc.ensure_ocr_server_started()
            if ok:
                started_at = time.monotonic()
                logger.info("ocr_server restarted successfully")
            else:
                logger.error("ocr_server restart failed")
        except Exception as exc:
            logger.error(f"Failed to restart ocr_server: {exc}")


async def on_startup():
    """
    app.state 的生命周期在定义app的时候就有了
    """
    from module.role_profiles import initialize

    if not os.environ.get("ENGINE_INTERNAL_TOKEN", "").strip():
        log_critical = getattr(logger, "critical", logger.error)
        log_critical(
            "SECURITY WARNING: ENGINE_INTERNAL_TOKEN is unset; OAS HTTP/WebSocket endpoints "
            "are running without shared-token authentication."
        )

    app.state.shutting_down = False
    await asyncio.to_thread(initialize)
    app.state.role_dispatcher = subprocess.Popen([sys.executable, "-m", "module.role_dispatcher"])
    app.state.dispatcher_started_at = time.monotonic()
    app.state.dispatcher_supervisor = asyncio.create_task(
        _supervise_dispatcher(app), name="role_dispatcher_supervisor"
    )
    app.state.daily_digest_supervisor = asyncio.create_task(
        _supervise_daily_digest(app), name="daily_digest_supervisor"
    )
    ocr_stop = threading.Event()
    app.state.ocr_supervisor_stop = ocr_stop
    ocr_thread = threading.Thread(
        target=_supervise_ocr_server,
        args=(app,),
        kwargs={"stop_event": ocr_stop},
        name="ocr_server_supervisor",
        daemon=True,
    )
    app.state.ocr_server_supervisor = ocr_thread
    ocr_thread.start()
    logger.info("OAS web service startup done")


async def on_shutdown():
    app.state.shutting_down = True
    ocr_stop = getattr(app.state, "ocr_supervisor_stop", None)
    if ocr_stop is not None:
        ocr_stop.set()
    for attr in ("dispatcher_supervisor", "daily_digest_supervisor"):
        supervisor = getattr(app.state, attr, None)
        if supervisor is not None and not supervisor.done():
            supervisor.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await supervisor
    ocr_thread = getattr(app.state, "ocr_server_supervisor", None)
    if ocr_thread is not None and ocr_thread.is_alive():
        await asyncio.to_thread(ocr_thread.join, 2.0)

    process = getattr(app.state, "role_dispatcher", None)
    if process and process.poll() is None:
        process.terminate()
        try:
            await asyncio.to_thread(process.wait, 15)
        except subprocess.TimeoutExpired:
            logger.error("role_dispatcher did not exit within 15s; killing")
            process.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                await asyncio.to_thread(process.wait, 5)

    await mm.shutdown()
    logger.info("OAS web service shutdown done")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await on_startup()
    yield
    await on_shutdown()


app = FastAPI(
    title="OAS",
    description="OAS web service",
    version="0.0.0",
    lifespan=lifespan,
)

# Pure ASGI middlewares (applied outermost-first in reverse order of add_middleware)
app.add_middleware(MaxBodySizeMiddleware)
app.add_middleware(InternalTokenMiddleware)

_cors_origins = [
    o.strip().rstrip("/")
    for o in os.environ.get("OAS_CORS_ORIGINS", "").split(",")
    if o.strip() and o.strip() != "*"
]
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Content-Type", "X-Engine-Token"],
    )


def _check_db_ok() -> bool:
    try:
        from module import role_store

        with role_store.database() as db:
            db.execute("SELECT 1").fetchone()
        return True
    except Exception:
        return False


def _check_ocr_status() -> tuple[bool, bool]:
    try:
        from module.ocr import rpc as ocr_rpc

        info = ocr_rpc.ocr_server_status()
        enabled = bool(info.get("enabled") or info.get("start_enabled"))
        alive = bool(info.get("alive"))
        return enabled, alive
    except Exception:
        return False, False


@app.get("/healthz")
async def healthz():
    proc = getattr(app.state, "role_dispatcher", None)
    dispatcher_alive = bool(proc is not None and proc.poll() is None)
    db_ok = await asyncio.to_thread(_check_db_ok)
    ocr_enabled, ocr_alive = await asyncio.to_thread(_check_ocr_status)
    healthy = db_ok and dispatcher_alive
    return JSONResponse(
        status_code=status.HTTP_200_OK if healthy else status.HTTP_503_SERVICE_UNAVAILABLE,
        content={
            "ok": healthy,
            "dispatcher_alive": dispatcher_alive,
            "db_ok": db_ok,
            "ocr_server_enabled": ocr_enabled,
            "ocr_server_alive": ocr_alive,
        },
        headers={"Cache-Control": "no-store"},
    )


app.include_router(role_router)
app.include_router(script_app)

# Legacy dev tools (home_app + tool_app + annotator static) are disabled by default.
if _env_flag("OAS_ENABLE_DEV_TOOLS"):
    from module.server.home_router import home_app
    from module.server.tool_router import tool_app

    app.include_router(home_app)
    app.include_router(tool_app)
    annotator_static_dir = Path(__file__).resolve().parent / "web" / "annotator" / "static"
    if annotator_static_dir.exists():
        app.mount(
            "/tool/annotator/static",
            NoCacheStaticFiles(directory=str(annotator_static_dir)),
            name="annotator_static",
        )

# Mount standalone multi-role workbench directly on FastAPI for local/non-Caddy deployments.
workbench_dir = Path(__file__).resolve().parents[2] / "workbench"


@app.get("/workbench", include_in_schema=False)
async def workbench_redirect():
    return RedirectResponse(url="/workbench/", status_code=status.HTTP_308_PERMANENT_REDIRECT)


if workbench_dir.is_dir():
    app.mount(
        "/workbench",
        NoCacheStaticFiles(directory=str(workbench_dir), html=True),
        name="workbench",
    )


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    error_id = uuid.uuid4().hex[:12]
    logger.error(
        f"Internal Server Error [{error_id}] {request.method} {request.url.path}",
        exc_info=True,
    )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "message": "服务内部异常，请稍后重试",
            "error_id": error_id,
        },
        headers={"Cache-Control": "no-store"},
    )


def fastapi_app():
    parser = argparse.ArgumentParser(description="OAS web service")
    parser.add_argument(
        "-k", "--key", type=str, help="Password of OAS. No password by default"
    )
    parser.add_argument(
        "--cdn",
        action="store_true",
        help="Use jsdelivr cdn for pywebio static files (css, js). Self host cdn by default.",
    )
    parser.add_argument(
        "--run",
        nargs="+",
        type=str,
        help="Run OAS by config names on startup",
    )
    args, _ = parser.parse_known_args()

    runs = None
    if args.run:
        runs = args.run
    elif State.deploy_config.Run:
        tmp = State.deploy_config.Run.split(",")
        runs = [l.strip(" ['\"]") for l in tmp if len(l)]
    app.state.script_instances = runs

    return app
