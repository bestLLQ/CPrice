"""Regression tests for crash-isolated SK minting and identity rotation."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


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


def test_frozen_mint_timeout_returns_empty(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CPRICE_SK_MINT_TIMEOUT", "5")
    from backend import identity

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(identity, "is_frozen", lambda: True)
    monkeypatch.setattr(identity.subprocess, "run", timeout)

    assert identity.mint_sk() == ""


def test_no_embedded_fallback_sk_remains(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CPRICE_FALLBACK_SK", "E" * 92)
    from backend import identity

    # The old shared/bootstrap token path must be gone completely.
    for name in (
        "GENERIC_FALLBACK_SK", "template_sk", "is_fallback_sk",
        "profile_uses_fallback_sk", "upgrade_sk_if_needed",
    ):
        assert not hasattr(identity, name), name


def test_device_reset_fails_without_writing_profile_when_mint_is_unavailable(
        monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import identity
    from backend.paths import profile_file

    monkeypatch.setattr(identity, "mint_sk", lambda prof=None: "")

    with pytest.raises(RuntimeError) as exc:
        identity.ensure_profile(force=True)
    assert "设备 SK 铸造失败" in str(exc.value)
    assert "内置" not in str(exc.value)
    assert not profile_file().exists()


def _legacy_profile() -> dict:
    return {
        "uuid": "0123456789abcdef",
        "oaid": "A" * 64,
        "shumeiid_fingerprint": "B" * 48,
        "shumeiid_ts": "20240101000000",
        "shumeiid": "20240101000000" + "B" * 48,
        "sk": "8" * 92,
        "sk_source": "existing",
        "device_trait": "KB2000",
        "device_brand": "OnePlus",
        "android_version": "14",
        "build_id": "UKQ1.230924.001",
        "identity_version": 1,
        "first_install_time": 1700000000000,
        "battery_level": 80.0,
        "is_charging": 0,
    }


def test_legacy_profile_is_reused_never_rotated(monkeypatch, tmp_path):
    """旧版画像绝不自动轮换：uuid/OAID/指纹/SK 原样保留，只补元数据。"""
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import identity
    from backend.paths import profile_file

    old = _legacy_profile()
    profile_file().write_text(json.dumps(old), encoding="utf-8")

    def _no_mint():
        raise AssertionError("reusing a legacy profile must not mint a new SK")

    monkeypatch.setattr(identity, "mint_sk", _no_mint)

    prof = identity.ensure_profile()
    saved = json.loads(profile_file().read_text(encoding="utf-8"))

    assert prof["uuid"] == old["uuid"]
    assert prof["oaid"] == old["oaid"]
    assert prof["shumeiid_fingerprint"] == old["shumeiid_fingerprint"]
    assert prof["shumeiid"] == old["shumeiid"]
    assert prof["sk"] == old["sk"]
    assert prof["sk_source"] == "existing"
    assert prof["identity_version"] == identity.IDENTITY_VERSION == 2
    assert prof["managed_by"] == "cprice"
    assert saved == prof
    assert identity.profile_problems(saved) == []


def test_existing_sk_is_kept_even_if_not_mint_source(monkeypatch, tmp_path):
    """已有可用 SK（无论来源标记）都保留，不换设备、不丢登录态。"""
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import identity
    from backend.paths import profile_file

    attached_sk = (
        "9U76DJ8Y72PwGWYOgnFrk8tuzpoxn2y5UI8qYrpTekfv0xAlSqKVtf670RTN3EZdI2e3"
        "xMoM9yelrDqWv1Ohd6FpVj1y"
    )
    old = _legacy_profile()
    old["sk"] = attached_sk
    old["sk_source"] = "template"
    profile_file().write_text(json.dumps(old), encoding="utf-8")
    monkeypatch.setattr(identity, "mint_sk", lambda prof=None: "Q" * 92)

    prof = identity.ensure_profile()
    saved = json.loads(profile_file().read_text(encoding="utf-8"))
    assert prof["sk"] == attached_sk
    assert prof["sk_source"] == "template"
    assert saved["uuid"] == old["uuid"]


def test_unusable_profile_rebuilds_and_keeps_backup(monkeypatch, tmp_path):
    """核心身份字段损坏时才重建，且旧 profile 落 .bak 备份可找回。"""
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import identity
    from backend.paths import profile_file

    old = _legacy_profile()
    old["sk"] = ""  # 核心字段损坏
    profile_file().write_text(json.dumps(old), encoding="utf-8")
    monkeypatch.setattr(identity, "mint_sk", lambda prof=None: "R" * 92)

    prof = identity.ensure_profile()
    assert prof["uuid"] != old["uuid"]
    assert prof["sk"] == "R" * 92
    backups = list(tmp_path.glob("device_profile.json.bak-*"))
    assert len(backups) == 1
    assert json.loads(backups[0].read_text(encoding="utf-8")) == old
    assert prof["oaid"] != old["oaid"]


def test_device_reset_propagates_mint_failure(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import dewu_bridge, identity
    from backend.paths import session_file

    session_file().write_text(
        '{"phone":"13800138000","uuid":"0123456789abcdef"}', encoding="utf-8")
    monkeypatch.setattr(identity, "mint_sk", lambda prof=None: "")

    with pytest.raises(RuntimeError):
        dewu_bridge.reset_device()

    # The old session is preserved for a retry; nothing was half-written.
    assert "13800138000" in session_file().read_text(encoding="utf-8")


def test_refresh_sk_after_403_updates_profile_and_session(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import identity
    from backend.paths import profile_file, session_file

    prof = identity.new_profile()
    prof["sk"] = "O" * 92
    prof["sk_source"] = "mint"
    prof["sk_issued_at"] = 1
    profile_file().write_text(json.dumps(prof), encoding="utf-8")
    session_file().write_text(
        json.dumps({"uuid": prof["uuid"], "sk": "O" * 92}), encoding="utf-8")
    monkeypatch.setattr(identity, "mint_sk", lambda prof=None: "N" * 92)

    assert identity.refresh_sk("test-403") == "N" * 92
    saved_prof = json.loads(profile_file().read_text(encoding="utf-8"))
    saved_session = json.loads(session_file().read_text(encoding="utf-8"))
    assert saved_prof["sk"] == "N" * 92
    assert saved_prof["sk_refresh_reason"] == "test-403"
    assert saved_session["sk"] == "N" * 92
    assert saved_prof["uuid"] == prof["uuid"]


def test_mint_result_file_round_trip(monkeypatch, tmp_path):
    from backend import identity

    monkeypatch.setattr(identity, "mint_sk_inprocess", lambda prof=None: "B" * 92)
    out = tmp_path / "nested" / "result.json"

    assert identity.write_mint_result(out) is True
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload == {"ok": True, "sk": "B" * 92}


def test_profile_problems_tolerates_non_string_shumeiid_ts(monkeypatch, tmp_path):
    """A corrupt timestamp must be reported, never raise TypeError."""
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import identity

    prof = identity.new_profile()
    prof["sk"] = "Z" * 92
    prof["sk_source"] = "mint"
    prof["shumeiid_ts"] = 20240101000000  # numeric legacy corruption

    problems = identity.profile_problems(prof)
    assert "shumeiid_ts 格式不正确" in problems
    assert "shumeiid 与时间戳/指纹不一致" in problems


def test_ensure_profile_honours_explicit_catalog_model(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import identity

    spec = {d["device_trait"]: d for d in identity.catalog_devices()}["PJD110"]
    monkeypatch.setattr(identity, "mint_sk", lambda prof=None: "5" * 92)

    prof = identity.ensure_profile(force=True, spec=spec)
    assert prof["device_trait"] == "PJD110"
    assert prof["device_brand"] == "OnePlus"
    assert prof["screen_width"] == spec["screen_width"]
    assert identity.profile_problems(prof) == []


def test_frozen_mint_logs_hex_code_cfg_hint_and_stderr(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import identity

    class _CfgCrash:
        returncode = 3221226505  # 0xC0000409 STATUS_STACK_BUFFER_OVERRUN
        stderr = b"fatal: unicorn longjmp aborted"

    monkeypatch.setattr(identity, "is_frozen", lambda: True)
    monkeypatch.setattr(identity.subprocess, "run", lambda *a, **k: _CfgCrash())

    with caplog.at_level("WARNING", logger="backend.identity"):
        assert identity.mint_sk() == ""

    joined = "\n".join(caplog.messages)
    assert "3221226505" in joined
    assert "0xC0000409" in joined
    assert "GUARD_CF" in joined
    assert "unicorn longjmp aborted" in joined


def test_harness_find_sk_mint_dir_uses_meipass_when_frozen(monkeypatch, tmp_path):
    sm_dir = ROOT / "backend" / "sk_mint"
    if str(sm_dir) not in sys.path:
        sys.path.insert(0, str(sm_dir))
    import harness

    fake_meipass = tmp_path / "_MEI12345"
    target = fake_meipass / "backend" / "sk_mint" / "assets"
    target.mkdir(parents=True)
    (target / "libszstone.so").write_bytes(b"\x7fELF")

    monkeypatch.delenv("SZ_MINT_DIR", raising=False)
    resolved = harness._find_sk_mint_dir(here=str(fake_meipass), meipass=str(fake_meipass))
    assert Path(resolved) == fake_meipass / "backend" / "sk_mint"


def test_sk_arg_uses_fixed_profile_and_rotates_tkuid_only(monkeypatch):
    """SK mint 的硬件/安装身份固定，只有 tkuid 每次轮换。"""
    from backend import identity

    prof = {
        "uuid": "0123456789abcdef",
        "oaid": "A" * 64,
        "shumeiid": "20240101000000" + "B" * 48,
        "device_brand": "OnePlus",
        "device_trait": "KB2000",
        "sk": "old",
    }
    monkeypatch.setattr(identity.secrets, "token_hex", lambda n: "1" * (n * 2))
    first = identity._sk_arg_from_profile(prof)

    monkeypatch.setattr(identity.secrets, "token_hex", lambda n: "2" * (n * 2))
    second = identity._sk_arg_from_profile(prof)

    from backend.sk_mint.libargs import getf, pairs
    assert len(pairs(first)) == len(pairs(second))
    assert getf(first, "dme") == "KB2000"
    assert getf(first, "dbra") == getf(second, "dbra") == "OnePlus"
    assert getf(first, "ifaid") == getf(second, "ifaid") == prof["uuid"]
    assert getf(first, "dmc") == getf(second, "dmc")
    assert getf(first, "tkuid") == "1" * 16
    assert getf(second, "tkuid") == "2" * 16
    assert getf(first, "sk") == getf(second, "sk") == ""


def test_refresh_sk_passes_current_profile_to_mint(monkeypatch, tmp_path):
    monkeypatch.setenv("CPRICE_DATA_DIR", str(tmp_path))
    from backend import identity
    from backend.paths import profile_file, session_file

    prof = identity.new_profile()
    prof["sk"] = "O" * 92
    profile_file().write_text(json.dumps(prof), encoding="utf-8")
    session_file().write_text(
        json.dumps({"uuid": prof["uuid"], "sk": "O" * 92}), encoding="utf-8")

    seen = {}

    def fake_mint(arg_prof):
        seen.update(arg_prof or {})
        return "N" * 92

    monkeypatch.setattr(identity, "mint_sk", fake_mint)
    assert identity.refresh_sk("test-403") == "N" * 92
    assert seen.get("uuid") == prof["uuid"]
    assert seen.get("device_trait") == prof["device_trait"]
