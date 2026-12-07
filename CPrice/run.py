"""CPrice desktop & local server launcher (Windows .exe / macOS .app / CLI)."""
from __future__ import annotations

import faulthandler
import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Keep the redirected stream alive for the whole process lifetime.
_STDIO_STREAM = None
_CRASH_LOG_STREAM = None
_CRASH_LOG_PATH: Path | None = None
_HOOKS_INSTALLED = False


def _ensure_stdio() -> None:
    """PyInstaller windowed builds (console=False) set stdio to None.

    Uvicorn's default formatter calls ``sys.stdout.isatty()`` and logging
    handlers write to ``sys.stderr``; both crash when those are ``None``.
    Redirect them to a log file inside the app data directory instead.
    """
    global _STDIO_STREAM
    if sys.stdout is not None and sys.stderr is not None:
        return
    stream = None
    try:
        from backend.paths import data_dir

        log_dir = data_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        stream = open(log_dir / "cprice.log", "a", encoding="utf-8", buffering=1)
    except Exception:  # noqa: BLE001 - never block startup on logging
        try:
            stream = open(os.devnull, "w", encoding="utf-8")
        except Exception:  # noqa: BLE001
            return
    _STDIO_STREAM = stream
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream
    if sys.stdin is None:
        try:
            sys.stdin = open(os.devnull, "r", encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass


def _setup_crash_logging() -> Path | None:
    """Enable fatal-signal and uncaught-exception diagnostics.

    ``cprice.log`` contains normal application/API errors. ``crash.log`` is a
    separate, line-buffered stream passed to ``faulthandler`` so a native
    access violation can still leave a stack dump on Windows. The stream must
    stay open for the process lifetime.
    """
    global _CRASH_LOG_STREAM, _CRASH_LOG_PATH, _HOOKS_INSTALLED
    if _CRASH_LOG_PATH is not None:
        return _CRASH_LOG_PATH
    try:
        from backend.paths import data_dir

        log_dir = data_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / "crash.log"
        stream = open(path, "a", encoding="utf-8", buffering=1)
        stream.write(
            f"\n--- CPrice crash log opened {time.strftime('%Y-%m-%d %H:%M:%S')} "
            f"pid={os.getpid()} platform={sys.platform} ---\n"
        )
        stream.flush()
        faulthandler.enable(file=stream, all_threads=True)
        _CRASH_LOG_STREAM = stream
        _CRASH_LOG_PATH = path
    except Exception:  # noqa: BLE001 - diagnostics must never block startup
        return None

    if not _HOOKS_INSTALLED:
        import logging

        crash_logger = logging.getLogger("cprice.crash")

        def _log_uncaught(exc_type, exc_value, exc_tb) -> None:
            crash_logger.critical(
                "Unhandled main-thread exception",
                exc_info=(exc_type, exc_value, exc_tb),
            )

        def _log_thread_uncaught(args) -> None:
            crash_logger.critical(
                "Unhandled exception in thread %s",
                getattr(args.thread, "name", "?"),
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            )

        sys.excepthook = _log_uncaught
        threading.excepthook = _log_thread_uncaught
        _HOOKS_INSTALLED = True
    return _CRASH_LOG_PATH


def _uvicorn_config(app, port: int):
    import uvicorn

    # log_config=None skips uvicorn's dictConfig/formatter (the isatty crash).
    return uvicorn.Config(
        app, host="127.0.0.1", port=port,
        log_level="warning", log_config=None, access_log=False,
    )


def _configure_logging() -> Path | None:
    """Configure console logging plus an always-on ``cprice.log`` file."""
    import logging

    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    handlers: list[logging.Handler] = []
    log_path = None
    try:
        from backend.paths import data_dir

        log_dir = data_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / "cprice.log"
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setFormatter(formatter)
        handlers.append(file_handler)
    except Exception:  # noqa: BLE001 - fall back to console-only logging
        log_path = None

    # In windowed builds stderr is already redirected to cprice.log. Avoid a
    # duplicate StreamHandler in that case; the FileHandler above is canonical.
    if _STDIO_STREAM is None and sys.stderr is not None:
        stream_handler = logging.StreamHandler(sys.stderr)
        stream_handler.setFormatter(formatter)
        handlers.append(stream_handler)

    logging.basicConfig(level=logging.INFO, handlers=handlers, force=True)
    return log_path


def _pick_port(preferred: int = 8788) -> int:
    for port in [preferred] + list(range(preferred + 1, preferred + 30)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return preferred


def _mint_sk_child(args: list[str]) -> int:
    """Internal CLI used by identity.py to isolate native SK minting.

    Windowed PyInstaller builds have no console, so the result is exchanged
    through a temporary JSON file rather than stdout.
    """
    if len(args) != 1:
        return 2
    # In windowed builds sys.stderr is None even when the parent attached a
    # stderr pipe; bind fd 2 so Python tracebacks reach the parent's logs.
    if sys.stderr is None:
        try:
            sys.stderr = os.fdopen(2, "w", encoding="utf-8", errors="replace", buffering=1)
        except Exception:  # noqa: BLE001
            pass
    if sys.stdout is None:
        try:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    from backend.identity import write_mint_result

    return 0 if write_mint_result(args[0]) else 1


def _prf_worker_child() -> int:
    """Internal CLI: run the isolated Unicorn PRF worker (see native/prf_proxy)."""
    from backend.paths import code_572_dir

    code_dir = str(code_572_dir())
    if code_dir not in sys.path:
        sys.path.insert(0, code_dir)
    from dewu572.native.prf_worker import main as worker_main

    return worker_main()


def _warmup_prf() -> None:
    """Pre-start the PRF worker so the first request does not pay for it."""
    try:
        from backend.paths import code_572_dir

        code_dir = str(code_572_dir())
        if code_dir not in sys.path:
            sys.path.insert(0, code_dir)
        from dewu572 import native

        native.warmup()
    except Exception:  # noqa: BLE001 - warmup is optional
        import logging

        logging.getLogger("cprice.prf").warning("PRF warmup failed", exc_info=True)


def main() -> int:
    # Internal worker subcommands must not contend with the parent over
    # cprice.log / crash.log.
    if len(sys.argv) >= 2 and sys.argv[1] == "--prf-worker":
        return _prf_worker_child()
    if len(sys.argv) >= 2 and sys.argv[1] == "--mint-sk-json":
        return _mint_sk_child(sys.argv[2:])

    _ensure_stdio()
    _setup_crash_logging()

    _configure_logging()

    import uvicorn

    from backend.app import app

    port = int(os.environ.get("CPRICE_PORT") or _pick_port(8788))
    url = f"http://127.0.0.1:{port}"

    server = uvicorn.Server(_uvicorn_config(app, port))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()

    # Wait briefly for server bind
    for _ in range(30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.1)

    # Windows defaults to the isolated Unicorn worker; paying its startup in
    # the background keeps the first search fast.
    if os.name == "nt":
        threading.Thread(target=_warmup_prf, name="prf-warmup", daemon=True).start()

    # 485 过码浏览器：有系统 Edge/Chrome 就零下载；都没有才后台下载 chromium
    # 到 AppData 持久化目录（不阻塞启动）。
    def _prefetch_browser() -> None:
        try:
            from backend.paths import code_572_dir

            code_dir = str(code_572_dir())
            if code_dir not in sys.path:
                sys.path.insert(0, code_dir)
            from captcha.page import prefetch_browser

            prefetch_browser()
        except Exception:  # noqa: BLE001 - prefetch is best effort
            import logging

            logging.getLogger("cprice.captcha").warning(
                "浏览器预取失败（首次过码时会重试）", exc_info=True)

    threading.Thread(target=_prefetch_browser, name="browser-prefetch", daemon=True).start()

    if os.environ.get("CPRICE_HEADLESS") == "1":
        print(f"CPrice running at {url}")
        try:
            while t.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            server.should_exit = True
        return 0

    try:
        import webview
        webview.create_window("CPrice · 品牌核价与价格趋势", url, width=1320, height=860, min_size=(960, 640))
        webview.start()
    except Exception:
        webbrowser.open(url)
        try:
            while t.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    finally:
        server.should_exit = True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
