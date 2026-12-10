"""共享测试夹具：禁用一切真实网络探测。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT), str(ROOT.parent / "code")):
    if p not in sys.path:
        sys.path.insert(0, p)

import pytest


@pytest.fixture(autouse=True)
def _no_public_ip_probe(monkeypatch):
    """ipvx 公网 IP 探测只属于运行时；测试里固定为空，避免真实 curl。"""
    from dewu572 import client

    monkeypatch.setattr(client, "_public_ip_probed", True)
    monkeypatch.setattr(client, "_public_ip_cache", "")
    yield
