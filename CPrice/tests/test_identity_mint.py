"""Regression tests for crash-isolated SK minting."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_frozen_mint_uses_child_process_and_reads_result(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import identity

    seen: dict[str, object] = {}
    expected = "A" * 92

    class _Proc:
        returncode = 0

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["kwargs"] = kwargs
        Path(cmd[-1]).write_text(json.dumps({"ok": True, "sk": expected}), encoding="utf-8")
        return _Proc()

    monkeypatch.setattr(identity, "is_frozen", lambda: True)
    monkeypatch.setattr(identity.subprocess, "run", fake_run)

    assert identity.mint_sk() == expected
    assert seen["cmd"][1:] == [identity.SK_MINT_FLAG, seen["cmd"][-1]]
    assert seen["kwargs"]["env"]["CPRICE_SK_MINT_INPROCESS"] == "1"
    assert seen["kwargs"]["check"] is False


def test_frozen_mint_child_crash_returns_empty_instead_of_raising(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import identity

    class _Crashed:
        returncode = -1073741819  # Windows STATUS_ACCESS_VIOLATION

    monkeypatch.setattr(identity, "is_frozen", lambda: True)
    monkeypatch.setattr(identity.subprocess, "run", lambda *a, **k: _Crashed())

    assert identity.mint_sk() == ""


def test_template_sk_has_builtin_fallback_without_device_file(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("CPRICE_FALLBACK_SK", raising=False)
    from backend import identity

    sk = identity.template_sk()
    assert sk == identity.GENERIC_FALLBACK_SK
    assert len(sk) == 92


def test_template_sk_does_not_read_stale_local_device_file(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("CPRICE_FALLBACK_SK", raising=False)
    local_profile = tmp_path / "device" / "device_profile.json"
    local_profile.parent.mkdir(parents=True)
    local_profile.write_text(json.dumps({"sk": "F" * 92}), encoding="utf-8")
    from backend import identity

    monkeypatch.setattr(identity, "app_root", lambda: tmp_path)
    assert identity.template_sk() == identity.GENERIC_FALLBACK_SK


def test_template_sk_can_be_overridden(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CPRICE_FALLBACK_SK", "E" * 92)
    from backend import identity

    assert identity.template_sk() == "E" * 92


def test_frozen_mint_timeout_returns_empty(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CPRICE_SK_MINT_TIMEOUT", "5")
    from backend import identity

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(identity, "is_frozen", lambda: True)
    monkeypatch.setattr(identity.subprocess, "run", timeout)

    assert identity.mint_sk() == ""


def test_device_reset_degrades_to_template_when_mint_crashes(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import identity

    class _Crashed:
        returncode = -1073741819

    monkeypatch.setattr(identity, "is_frozen", lambda: True)
    monkeypatch.setattr(identity.subprocess, "run", lambda *a, **k: _Crashed())
    monkeypatch.setattr(identity, "template_sk", lambda: "T" * 92)

    prof = identity.ensure_profile(force=True)
    assert prof["sk"] == "T" * 92
    assert prof["sk_source"] == "template"


def test_device_reset_reports_template_fallback_without_crashing(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import dewu_bridge, identity

    class _Crashed:
        returncode = -1073741819

    monkeypatch.setattr(identity, "is_frozen", lambda: True)
    monkeypatch.setattr(identity.subprocess, "run", lambda *a, **k: _Crashed())
    monkeypatch.setattr(identity, "template_sk", lambda: "T" * 92)

    result = dewu_bridge.reset_device()
    assert result["ok"] is True
    assert result["device_sk_source"] == "template"
    assert "内置 SK" in result["msg"]


def test_mint_result_file_round_trip(monkeypatch, tmp_path):
    from backend import identity

    monkeypatch.setattr(identity, "mint_sk_inprocess", lambda: "B" * 92)
    out = tmp_path / "nested" / "result.json"

    assert identity.write_mint_result(out) is True
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload == {"ok": True, "sk": "B" * 92}
