"""CPrice desktop & local server launcher (Windows .exe / macOS .app / CLI)."""
from __future__ import annotations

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


def _uvicorn_config(app, port: int):
    import uvicorn

    # log_config=None skips uvicorn's dictConfig/formatter (the isatty crash).
    return uvicorn.Config(
        app, host="127.0.0.1", port=port,
        log_level="warning", log_config=None, access_log=False,
    )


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
    from backend.identity import write_mint_result

    return 0 if write_mint_result(args[0]) else 1


def main() -> int:
    _ensure_stdio()

    if len(sys.argv) >= 2 and sys.argv[1] == "--mint-sk-json":
        return _mint_sk_child(sys.argv[2:])

    import logging

    import uvicorn

    from backend.app import app

    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )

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
