"""Local same-origin server entry point for the Windows application."""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import secrets
import socket
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from app.core.logging import get_logger
from app.desktop_brand import BRAND_NAME, BRAND_ZH, WINDOWS_APP_ID

_DESKTOP_PORT = 8765


def local_application(frontend: Path, port: int, token: str, report=None, garmin_notify=None):
    """Use a one-shot browser URL to establish the local HttpOnly session."""
    from fastapi import Request
    from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
    from fastapi.staticfiles import StaticFiles
    from app.main import create_app
    from app.services.coros_oauth import CALLBACK_PATH
    from app.services.mcp_owner_approval import OwnerFlows

    app = create_app(expose_api_root=False, expose_docs=False)
    app.state.mcp_owner_flows = OwnerFlows()
    app.state.desktop_startup = report
    if report:
        report("desktop_import_finished")
    bundle = getattr(sys, "_MEIPASS", None)
    data = os.environ.get("RUNNERDATA_HOME")
    if bundle and data:
        if report:
            report("desktop_sidecar_check")
        from app.core.config import get_settings
        from app.services.garmin_sidecar import configure_sidecar

        app.state.garmin_sidecar = configure_sidecar(
            Path(bundle) / "garmin-sidecar", Path(data), get_settings().DEFAULT_USER_ID, notify=garmin_notify,
        )
        if report:
            report("desktop_sidecar_checked")
    host = f"127.0.0.1:{port}"
    origin = f"http://{host}"
    bootstrap = secrets.token_urlsafe(32)

    @app.middleware("http")
    async def desktop_boundary(request: Request, call_next):
        if request.headers.get("host") != host:
            return JSONResponse({"message": "Invalid host"}, status_code=403)
        path = request.url.path
        # COROS 的官方授权回跳来自外部站点，SameSite=Strict 的本地会话 Cookie
        # 不会随该顶层 GET 发送。仅放行这一条精确回调路径；回调仍必须通过
        # 一次性 state、PKCE 和授权码交换校验，其他 API 保持原会话规则。
        oauth_callback = request.method == "GET" and path == CALLBACK_PATH
        if path.startswith("/api/") and path != "/api/v1/system/health" and not oauth_callback:
            supplied = request.cookies.get("runnerdata_local", "")
            if not secrets.compare_digest(supplied.encode(), token.encode()):
                return JSONResponse({"code": "UNAUTHORIZED", "message": f"请从{BRAND_ZH}启动器打开应用"}, status_code=401)
            if request.method not in {"GET", "HEAD", "OPTIONS"} and request.headers.get("origin") != origin:
                return JSONResponse({"code": "FORBIDDEN", "message": "请求来源不属于本地应用"}, status_code=403)
        response = await call_next(request)
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/__desktop/open", include_in_schema=False)
    async def open_browser(ticket: str):
        nonlocal bootstrap
        if not bootstrap or not secrets.compare_digest(ticket.encode(), bootstrap.encode()):
            return JSONResponse({"message": "启动链接已失效"}, status_code=403)
        bootstrap = ""
        response = RedirectResponse("/", status_code=303)
        response.set_cookie("runnerdata_local", token, httponly=True, samesite="strict")
        response.headers["Cache-Control"] = "no-store"
        return response

    app.mount("/assets", StaticFiles(directory=frontend / "assets"), name="desktop_assets")

    @app.get("/{route:path}", include_in_schema=False)
    def frontend_route(route: str):
        if route == "api" or route.startswith("api/"):
            return JSONResponse({"message": "Unknown API"}, status_code=404)
        return FileResponse(frontend / "index.html", headers={"Cache-Control": "no-cache"})

    return app, f"{origin}/__desktop/open?ticket={bootstrap}"



STAGES = {
    "desktop_environment_started": "正在初始化运行环境",
    "desktop_import_started": "正在加载本地服务组件",
    "desktop_database_started": "正在检查本地数据库",
    "desktop_migration_check": "正在检查数据库迁移状态",
    "desktop_migration_started": "正在初始化或更新数据库",
    "desktop_database_verified": "正在准备本地应用数据",
    "desktop_sidecar_check": "正在检查 Garmin 组件",
    "desktop_server_started": "正在启动本地服务",
    "desktop_health_check": "正在检查本地服务",
    "desktop_browser_started": "正在打开应用界面",
}

MILESTONES = {
    "desktop_environment_ready": (20, "运行环境已就绪"),
    "desktop_database_verified": (40, "本地数据库已就绪"),
    "desktop_listener_ready": (75, "本地服务已启动，正在检查连接"),
    "desktop_api_ready": (90, "服务已就绪"),
    "desktop_browser_dispatched": (100, "正在进入应用"),
}


class StartupFailure(RuntimeError):
    """A user-facing message that can safely appear in a dialog."""


class PortUnavailable(StartupFailure):
    """The fixed port is unavailable."""


def _native_error(message: str, log_path: Path, *, headless: bool) -> int:
    if headless or os.name != "nt":
        print(message, file=sys.stderr)
    else:
        ctypes.windll.user32.MessageBoxW(None, f"{message}\n\n日志位置\n{log_path}", BRAND_NAME, 0x10)
    return 1


def _open_browser(url: str) -> bool:
    if os.name == "nt":
        try:
            os.startfile(url)
        except OSError:
            return False
        return True
    import webbrowser
    return webbrowser.open(url)


def _serve(args, data_root, bundle, notify, stopping, entry_started):
    import asyncio
    from app.core.logging import configure_desktop_file_logging

    logger = get_logger("runnerdata.desktop")
    stage = "desktop_environment_started"
    started = time.perf_counter()

    def mark(event):
        nonlocal stage
        if event in STAGES:
            stage = event
            notify(("stage", STAGES[event]))
        if event in MILESTONES:
            notify(("progress", MILESTONES[event]))
        logger.info(event, extra={"elapsed_ms": round((time.perf_counter() - started) * 1000)})

    try:
        configure_desktop_file_logging(data_root)
    except OSError:
        notify(("error", "无法写入运行日志。请检查本地数据目录的访问权限。"))
        return 1
    if entry_started is not None:
        logger.info("desktop_python_entry", extra={"elapsed_ms": round((time.perf_counter() - entry_started) * 1000)})
    if os.name == "nt":
        created, exited, kernel, user = (ctypes.c_ulonglong() for _ in range(4))
        library = ctypes.windll.kernel32
        library.GetCurrentProcess.restype = ctypes.c_void_p
        if library.GetProcessTimes(ctypes.c_void_p(library.GetCurrentProcess()), ctypes.byref(created),
                                   ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)):
            runtime_ms = max(0, round((time.time() + 11644473600 - created.value / 1e7) * 1000))
            logger.info("desktop_process_age_at_service_start", extra={"elapsed_ms": runtime_ms})
    try:
        mark("desktop_environment_started")
        if not args.frontend or not (args.frontend / "index.html").is_file():
            raise StartupFailure(f"检查界面文件失败。请重新安装{BRAND_ZH}。")
        # Pick the local SQLite profile before importing modules that read settings.
        os.environ.pop("DATABASE_URL", None)
        # APP_ENV 必须显式置 prod：Settings 默认是 dev，打包后没有任何环节改过它，
        # 发布包里 `/api/v1/system` 会把 env=dev 回显给前端（2026-12-01 发布审计 H1）。
        os.environ.update(RUNNERDATA_DESKTOP="1", RUNNERDATA_HOME=str(data_root),
                          CORS_ORIGINS="", API_V1_PREFIX="/api/v1", APP_ENV="prod")
        try:
            from app.core.credential_key import ensure_root_key_for_desktop

            ensure_root_key_for_desktop(data_root)
        except Exception:
            logger.exception("root_key_init_unavailable")

        mark("desktop_environment_ready")
        if stopping.is_set():
            return 0
        with socket.socket() as listener:
            if os.name == "nt":
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                listener.bind(("127.0.0.1", args.port))
            except OSError as exc:
                raise PortUnavailable(f"无法监听 127.0.0.1:{args.port}。请关闭占用端口的应用后再启动。") from exc
            mark("desktop_import_started")
            import uvicorn
            from app.core.db import engine
            from app.services.coros_oauth import REGISTERED_REDIRECT_URI

            if args.port != urlsplit(REGISTERED_REDIRECT_URI).port:
                raise RuntimeError("Desktop callback port mismatch")

            app = None
            try:
                app, open_url = local_application(args.frontend.resolve(), args.port,
                                                  secrets.token_urlsafe(32), mark,
                                                  notify if not args.no_browser else None)
                if stopping.is_set():
                    return 0
                mark("desktop_server_started")

                class LocalServer(uvicorn.Server):
                    async def main_loop(self):
                        if stopping.is_set():
                            self.should_exit = True
                            return
                        mark("desktop_listener_ready")
                        mark("desktop_health_check")
                        import httpx

                        try:
                            async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
                                response = await client.get(f"http://127.0.0.1:{args.port}/api/v1/system/health")
                                response.raise_for_status()
                                health = response.json()
                                if health.get("status") != "ok" or health.get("db") != "ok":
                                    raise StartupFailure("本地服务未通过健康检查。")
                        except (httpx.HTTPError, ValueError, StartupFailure):
                            logger.exception("desktop_health_check_failed")
                            self.health_failed = True
                            self.should_exit = True
                            return
                        mark("desktop_api_ready")
                        if not args.no_browser and not stopping.is_set():
                            mark("desktop_browser_started")
                            if not await asyncio.to_thread(_open_browser, open_url):
                                self.browser_failed = True
                                self.should_exit = True
                                return
                            mark("desktop_browser_dispatched")
                            notify(("running", ""))
                        await super().main_loop()

                    async def on_tick(self, counter):
                        if stopping.is_set():
                            await asyncio.to_thread(app.state.mcp_owner_flows.cancel_all)
                            self.should_exit = True
                        return await super().on_tick(counter)

                config = uvicorn.Config(app, host="127.0.0.1", port=args.port, access_log=False, log_config=None)
                server = LocalServer(config)
                server.browser_failed = False
                server.health_failed = False
                server_exit = None
                try:
                    server.run(sockets=[listener])
                except SystemExit as exc:
                    # Uvicorn uses SystemExit for failed lifespan startup.
                    server_exit = exc
                if server.health_failed:
                    raise StartupFailure("本地服务未通过健康检查。请查看运行日志。")
                if server.browser_failed:
                    raise StartupFailure("无法打开系统默认浏览器。请检查 Windows 的默认浏览器设置后重新启动。")
                if server_exit is not None or (not server.started and not stopping.is_set()):
                    if getattr(app.state, "sqlite_guard_status", None) == "FAILED":
                        raise StartupFailure("本地数据库检查失败。请保留现有数据文件，并查看运行日志。") from server_exit
                    raise StartupFailure("本地服务启动失败。请查看运行日志。") from server_exit
            finally:
                try:
                    sidecar = getattr(app.state, "garmin_sidecar", None) if app is not None else None
                    if sidecar is not None:
                        sidecar.stop()
                finally:
                    engine.dispose()
        mark("desktop_stopped")
        return 0
    except Exception as exc:
        logger.exception("desktop_startup_or_service_failed", extra={"code": stage})
        message = str(exc) if isinstance(exc, StartupFailure) else f"{STAGES[stage]}时遇到问题。请查看运行日志。"
        if not bundle and isinstance(exc, PortUnavailable):
            raise
        notify(("error", message))
        return 1
    finally:
        logging.shutdown()


def main(entry_started=None):
    from threading import Event

    parser = argparse.ArgumentParser()
    bundle = getattr(sys, "_MEIPASS", None)
    local_app_data = os.environ.get("LOCALAPPDATA") if bundle else None
    parser.add_argument("--data-root", type=Path, default=Path(local_app_data) / "RunnerData" if local_app_data else None)
    parser.add_argument("--frontend", type=Path, default=Path(bundle) / "frontend" if bundle else None)
    parser.add_argument("--maintenance", choices=["backup", "restore", "open-copy", "fit-backfill"])
    parser.add_argument("--limit", type=int, default=5,
                        help="fit-backfill 单次最多下载的 FIT 数量（厂商每日配额 50，保守取 5）")
    parser.add_argument("--port", type=int, default=_DESKTOP_PORT)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if not args.data_root or not args.data_root.is_absolute():
        parser.error("An absolute data root is required")
    if args.port != _DESKTOP_PORT:
        parser.error(f"RunnerData requires the fixed loopback port {_DESKTOP_PORT}")
    data_root = args.data_root.resolve()
    log_path = data_root / "logs" / "runnerdata.log"
    if bundle and os.name == "nt":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(WINDOWS_APP_ID)
    if args.maintenance == "fit-backfill":
        # FIT 补全不进 UI：它是配额受限的运维动作，给 CLI 入口即可（发布审计 B3）。
        from app.core.logging import configure_desktop_file_logging
        from app.desktop_maintenance import run_fit_backfill

        os.environ.update(RUNNERDATA_DESKTOP="1", RUNNERDATA_HOME=str(data_root),
                          CORS_ORIGINS="", API_V1_PREFIX="/api/v1", APP_ENV="prod")
        try:
            configure_desktop_file_logging(data_root)
        except OSError:
            pass
        return run_fit_backfill(data_root, limit=max(1, min(int(args.limit), 50)))
    if args.maintenance:
        from app.desktop_maintenance import select_profile

        selected = select_profile(args.maintenance, data_root, Path(bundle) / "brand/RunnerData.ico" if bundle else None)
        if selected is None:
            return 0
        data_root = selected.resolve()
        log_path = data_root / "logs" / "runnerdata.log"
    if bundle and os.name == "nt" and not args.no_browser:
        try:
            from app.desktop_window import DesktopWindow

            return DesktopWindow(
                Path(bundle) / "brand", log_path,
                lambda notify, stopping: _serve(args, data_root, bundle, notify, stopping, entry_started),
            ).run()
        except Exception:
            from app.core.logging import configure_desktop_file_logging

            try:
                configure_desktop_file_logging(data_root)
                get_logger("runnerdata.desktop").exception("desktop_window_failed")
            except OSError:
                pass
            return _native_error(f"{BRAND_ZH}启动窗口未能打开。", log_path, headless=False)

    if not bundle and (not args.frontend or not (args.frontend / "index.html").is_file()):
        parser.error("A built frontend is required")

    def notify(item):
        kind, message = item
        if kind == "error" and sys.stderr is not None:
            print(f"{message}\n{log_path}", file=sys.stderr)

    try:
        return _serve(args, data_root, bundle, notify, Event(), entry_started)
    except PortUnavailable as exc:
        parser.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())

