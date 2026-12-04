"""Path resolution for CPrice (dev & PyInstaller frozen modes)."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from platformdirs import user_data_dir


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent.parent


def code_572_dir() -> Path:
    """Locate 5.72.0/code containing dewu572, login572.py, captcha_pass.py."""
    bundled = app_root() / "code572"
    if bundled.is_dir():
        return bundled
    return app_root().parent / "code"


def frontend_dist_dir() -> Path:
    return app_root() / "frontend" / "dist"


def data_dir() -> Path:
    env_dir = (os.environ.get("CPRICE_DATA_DIR") or "").strip()
    base = Path(env_dir) if env_dir else Path(user_data_dir("CPrice", "CPrice"))
    base.mkdir(parents=True, exist_ok=True)
    return base


def session_file() -> Path:
    return data_dir() / "session.json"


def profile_file() -> Path:
    return data_dir() / "device_profile.json"


def db_file() -> Path:
    return data_dir() / "cprice.db"


def image_cache_dir() -> Path:
    d = data_dir() / "img_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d
