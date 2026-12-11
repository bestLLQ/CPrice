"""First-run device identity provisioning.

Every install owns one complete device identity: a real handset record from
:file:`device_catalog.json`, a per-install ``uuid`` / OAID / Shumei fingerprint,
battery + first-install telemetry, and an SK minted online for that identity.
No shared/bootstrap SK is embedded in the application.

A profile is written only after the SK has been minted successfully.  An
existing identity is NEVER rotated automatically: legacy profiles keep their
uuid / OAID / shumeiid / SK (and therefore their login session); only missing
metadata is backfilled.  A brand-new identity is created only on first run,
when the core identity fields are unusable, or via the explicit
"重建设备身份" button (``force=True``).  Every replacement keeps a timestamped
``.bak-*`` copy of the previous profile so history can be restored.
"""
from __future__ import annotations

import importlib
import hashlib
import json
import logging
import os
import random
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from .paths import app_root, data_dir, is_frozen, profile_file, session_file

logger = logging.getLogger(__name__)

SK_MIN_LENGTH = 40
SK_MINT_FLAG = "--mint-sk-json"
SK_MINT_TIMEOUT = 60.0
# HTTP 403 后重新铸造 SK 的最小间隔。403 常见于 SK 与设备指纹不匹配；
# 自动重铸一次即可恢复，但绝不能在批量请求里反复铸造。
SK_REFRESH_COOLDOWN = 300.0

# v2 = complete real-device record + install-local identity + online-minted SK.
# v1 profiles kept uuid/oaid and were patched in place, which is exactly what
# must not happen anymore.
IDENTITY_VERSION = 2
CATALOG_SCHEMA_VERSION = 1
CATALOG_FILENAME = "device_catalog.json"

_last_refresh_at: dict[str, float] = {}
_catalog_lock = threading.Lock()
_catalog_cache: dict[str, Any] | None = None
_catalog_cache_key: tuple[str, float] | None = None

# Fields copied atomically from one catalog record.  They must always agree
# with each other; splicing values from different models is rejected.
SPEC_FIELDS = (
    "device_trait",
    "device_brand",
    "model_name",
    "release_year",
    "screen_width",
    "screen_height",
    "screen_ppi",
    "screen_dpi",
    "screen_density",
    "battery_mah",
    "soc",
    "ram_gb",
    "storage_gb",
    "android_version",
    "build_id",
)

_IDENTITY_HEX_FIELDS = {
    "uuid": 16,
    "oaid": 64,
    "shumeiid_fingerprint": 48,
}

# Runtime telemetry is derived from the same profile as the static fingerprint.
# Values must look like a real handset: battery evolves over elapsed time and
# CPU/memory move slowly instead of being re-rolled on every request.
TELEMETRY_VERSION = 1
CPU_TARGET_WINDOW_MS = 20_000
CPU_STEP_MS = 5_000
CPU_WEIGHTS = (34, 42, 19, 5)
MEM_TARGET_WINDOW_MS = 10_000
BATTERY_START_CHARGING = 15.0
BATTERY_STOP_CHARGING = 99.5


def _catalog_path() -> Path:
    return app_root() / "backend" / CATALOG_FILENAME


def _fail_catalog(path: Path, detail: str) -> RuntimeError:
    return RuntimeError(
        f"设备规格库不可用：{path}（{detail}）。"
        "请重新安装完整程序或恢复 backend/device_catalog.json。"
    )


def _is_placeholder(value: Any) -> bool:
    text = str(value or "").strip()
    return (not text) or "<" in text or "YOUR_" in text or text.lower() in {
        "unknown", "todo", "placeholder", "n/a",
    }


def _require_int(record: dict[str, Any], key: str, low: int, high: int,
                 path: Path) -> None:
    value = record.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise _fail_catalog(path, f"{record.get('device_trait')!r} 的 {key} 必须是整数")
    if not low <= value <= high:
        raise _fail_catalog(path, f"{record.get('device_trait')!r} 的 {key}={value} 超出范围")


def _validate_record(record: Any, path: Path, seen: set[str]) -> dict[str, Any]:
    if not isinstance(record, dict):
        raise _fail_catalog(path, "devices 中存在非对象记录")
    for key in ("device_trait", "device_brand", "model_name", "android_version",
                "build_id", "soc"):
        value = record.get(key)
        if not isinstance(value, str) or _is_placeholder(value):
            raise _fail_catalog(path, f"字段 {key} 缺失或包含占位符")
    trait = record["device_trait"]
    if trait in seen:
        raise _fail_catalog(path, f"device_trait 重复：{trait}")
    seen.add(trait)

    _require_int(record, "release_year", 2008, 2030, path)
    _require_int(record, "screen_width", 320, 4320, path)
    _require_int(record, "screen_height", 480, 10000, path)
    _require_int(record, "screen_ppi", 100, 1200, path)
    _require_int(record, "screen_dpi", 120, 1440, path)
    _require_int(record, "battery_mah", 1000, 12000, path)
    _require_int(record, "ram_gb", 2, 32, path)
    _require_int(record, "storage_gb", 16, 2048, path)
    _require_int(record, "weight", 1, 1000, path)

    width = record["screen_width"]
    height = record["screen_height"]
    if height <= width:
        raise _fail_catalog(path, f"{trait!r} 的屏幕宽高不是竖屏物理分辨率")
    if not 1.5 <= height / width <= 2.6:
        raise _fail_catalog(path, f"{trait!r} 的屏幕宽高比异常")
    density = record.get("screen_density")
    if isinstance(density, bool) or not isinstance(density, (int, float)):
        raise _fail_catalog(path, f"{trait!r} 的 screen_density 必须是数字")
    expected = round(record["screen_dpi"] / 160.0, 3)
    if abs(float(density) - expected) > 0.011:
        raise _fail_catalog(
            path,
            f"{trait!r} 的屏密度 {density} 与 dpi {record['screen_dpi']} 不一致"
            f"（应为 {expected}）",
        )
    return record


def load_device_catalog() -> dict[str, Any]:
    """Load and validate the versioned real-device catalog (cached by mtime)."""
    global _catalog_cache, _catalog_cache_key

    path = _catalog_path()
    try:
        stat = path.stat()
    except OSError as exc:
        raise _fail_catalog(path, f"无法读取：{exc}") from exc
    key = (str(path), stat.st_mtime)
    with _catalog_lock:
        if _catalog_cache is not None and _catalog_cache_key == key:
            return _catalog_cache
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - surface a single clear error
            raise _fail_catalog(path, f"JSON 解析失败：{exc}") from exc
        if not isinstance(data, dict) or data.get("schema_version") != CATALOG_SCHEMA_VERSION:
            raise _fail_catalog(path, "schema_version 不匹配")
        devices = data.get("devices")
        if not isinstance(devices, list) or len(devices) < 8:
            raise _fail_catalog(path, "设备记录数量不足")
        seen: set[str] = set()
        for record in devices:
            _validate_record(record, path, seen)
        _catalog_cache = data
        _catalog_cache_key = key
        return data


def catalog_devices() -> list[dict[str, Any]]:
    return [dict(item) for item in load_device_catalog()["devices"]]


def _weighted_choice() -> dict[str, Any]:
    devices = load_device_catalog()["devices"]
    total = sum(int(item.get("weight") or 1) for item in devices)
    pick = secrets.randbelow(total)
    for item in devices:
        pick -= int(item.get("weight") or 1)
        if pick < 0:
            return dict(item)
    return dict(devices[-1])


def new_uuid() -> str:
    return secrets.token_bytes(8).hex()


def new_oaid() -> str:
    return secrets.token_bytes(16).hex().upper() + secrets.token_bytes(16).hex()


def new_fingerprint() -> str:
    return secrets.token_bytes(24).hex()


def _runtime_rng(prof: dict[str, Any], name: str, window: int = 0,
                 now_ms: int = 0) -> random.Random:
    """Deterministic per-device RNG; same uuid/window always gets one value."""
    seed = f"{prof.get('uuid') or 'device'}:{name}"
    if window:
        seed += f":{int(now_ms) // int(window)}"
    return random.Random(seed)


def _valid_number(value: Any, low: float, high: float) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and low <= float(value) <= high)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def evolve_runtime_telemetry(prof: dict[str, Any], now_ms: int | None = None) -> bool:
    """Evolve battery/CPU/memory in place without changing device identity.

    Battery is persisted with ``battery_updated_at`` and continues from the
    last observed value. CPU/memory are quantized but change at most one
    bounded step per update, so two requests never see a random jump.
    """
    if not isinstance(prof, dict):
        return False
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    changed = False

    def _set(key: str, value: Any) -> None:
        nonlocal changed
        if prof.get(key) != value:
            prof[key] = value
            changed = True

    mah = float(prof.get("battery_mah") or 4500)
    capacity_factor = _clamp(4500.0 / max(2000.0, mah), 0.75, 1.30)
    rate_rng = _runtime_rng(prof, "battery-rate")
    if not _valid_number(prof.get("battery_level"), 0, 100):
        level_rng = _runtime_rng(prof, "battery-initial")
        _set("battery_level", round(level_rng.uniform(45.0, 85.0), 1))
    if not _valid_number(prof.get("battery_drain_per_hour"), 2.0, 8.0):
        _set("battery_drain_per_hour",
             round(_clamp(rate_rng.uniform(3.0, 6.0) * capacity_factor, 3.0, 6.0), 3))
    if not _valid_number(prof.get("battery_charge_per_hour"), 8.0, 36.0):
        _set("battery_charge_per_hour",
             round(_clamp(rate_rng.uniform(18.0, 24.0) / capacity_factor, 18.0, 24.0), 3))
    if prof.get("is_charging") not in (0, 1):
        _set("is_charging", 0 if _runtime_rng(
            prof, "charging-initial").random() < 0.75 else 1)
    if not isinstance(prof.get("battery_updated_at"), int):
        _set("battery_updated_at", now_ms)
    if not isinstance(prof.get("battery_state_changed_at"), int):
        _set("battery_state_changed_at", prof["battery_updated_at"])

    battery_updated = int(prof["battery_updated_at"])
    if now_ms >= battery_updated:
        elapsed_minutes = max(0.0, (now_ms - battery_updated) / 60_000.0)
        level = float(prof["battery_level"])
        if prof["is_charging"] == 1:
            level = min(100.0, level + elapsed_minutes
                        * float(prof["battery_charge_per_hour"]) / 60.0)
            if level >= BATTERY_STOP_CHARGING:
                level = 100.0
                if now_ms - int(prof["battery_state_changed_at"]) >= 15 * 60_000:
                    _set("is_charging", 0)
                    _set("battery_state_changed_at", now_ms)
        else:
            level = max(0.0, level - elapsed_minutes
                        * float(prof["battery_drain_per_hour"]) / 60.0)
            if (level <= BATTERY_START_CHARGING
                    and now_ms - int(prof["battery_state_changed_at"]) >= 45 * 60_000):
                _set("is_charging", 1)
                _set("battery_state_changed_at", now_ms)
        _set("battery_level", round(level, 1))
        _set("battery_updated_at", now_ms)

    cpu_rng = _runtime_rng(prof, "cpu-initial")
    if not isinstance(prof.get("telemetry_cpu_busy"), int):
        _set("telemetry_cpu_busy", int(cpu_rng.choices((0, 1, 2, 3),
                                                       weights=CPU_WEIGHTS)[0]))
    if not isinstance(prof.get("telemetry_cpu_updated_at"), int):
        _set("telemetry_cpu_updated_at", now_ms)
    cpu_updated = int(prof["telemetry_cpu_updated_at"])
    if now_ms >= cpu_updated and now_ms - cpu_updated >= CPU_STEP_MS:
        target_rng = _runtime_rng(prof, "cpu-target", CPU_TARGET_WINDOW_MS, now_ms)
        target = int(target_rng.choices((0, 1, 2, 3), weights=CPU_WEIGHTS)[0])
        current = int(prof["telemetry_cpu_busy"])
        _set("telemetry_cpu_busy", current + _clamp(target - current, -1, 1))
        _set("telemetry_cpu_updated_at", now_ms)

    ram_mb = float(prof.get("ram_gb") or 8) * 1024.0
    mem_base = ram_mb * 0.378
    if not _valid_number(prof.get("mem_free_mb"), 1, ram_mb):
        mem_rng = _runtime_rng(prof, "mem-initial")
        _set("mem_free_mb", int(round(mem_base * mem_rng.uniform(0.353, 0.403))))
    if not isinstance(prof.get("mem_free_updated_at"), int):
        _set("mem_free_updated_at", now_ms)
    mem_updated = int(prof["mem_free_updated_at"])
    if now_ms >= mem_updated and now_ms - mem_updated >= MEM_TARGET_WINDOW_MS:
        mem_rng = _runtime_rng(prof, "mem-target", MEM_TARGET_WINDOW_MS, now_ms)
        target = int(round(mem_base * mem_rng.uniform(0.353, 0.403)))
        current = int(round(float(prof["mem_free_mb"])))
        max_step = max(16, int(mem_base * 0.015))
        delta = _clamp(target - current, -max_step, max_step)
        _set("mem_free_mb", int(round(_clamp(current + delta, 1, ram_mb))))
        _set("mem_free_updated_at", now_ms)

    if not isinstance(prof.get("telemetry_version"), int):
        _set("telemetry_version", TELEMETRY_VERSION)
    return changed


def runtime_telemetry_fields(prof: dict[str, Any]) -> dict[str, str]:
    """Runtime fields used by Dewu recExt-style telemetry payloads."""
    level = float(prof.get("battery_level") or 0)
    return {
        "batteryStat": json.dumps({
            "batteryLevel": f"{level:.1f}",
            "isCharging": str(int(prof.get("is_charging") or 0)),
            "isPowerSaveMode": "1" if level <= 20 else "0",
        }, separators=(",", ":")),
        "cpuBusy": str(int(prof.get("telemetry_cpu_busy") or 0)),
        "memFree": str(int(prof.get("mem_free_mb") or 0)),
    }

def _fresh_spec(spec: dict[str, Any] | None) -> dict[str, Any]:
    if spec is None:
        return _weighted_choice()
    path = _catalog_path()
    record = _validate_record(dict(spec), path, set())
    return {key: record[key] for key in SPEC_FIELDS}


def new_profile(spec: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a brand-new, internally consistent device profile (SK filled later).

    ``spec`` is normally a record from the catalog.  Passing a partial or
    cross-model record is rejected by :func:`_validate_record`.
    """
    chosen = _fresh_spec(spec)
    now = int(time.time())

    # Install happened in the last 30 days; the device SDK ran shortly after.
    first_install = now - 3600 - secrets.randbelow(30 * 24 * 3600 - 3600)
    shumei_epoch = min(now, first_install + 30 + secrets.randbelow(870))
    shumei_ts = time.strftime("%Y%m%d%H%M%S", time.localtime(shumei_epoch))
    fp = new_fingerprint()

    prof: dict[str, Any] = {
        "uuid": new_uuid(),
        "oaid": new_oaid(),
        "shumeiid_fingerprint": fp,
        "shumeiid_ts": shumei_ts,
        "shumeiid": shumei_ts + fp,
        "first_install_time": first_install * 1000,
        "battery_level": round(25.0 + secrets.randbelow(750) / 10.0, 1),
        "is_charging": secrets.choice([0, 0, 0, 1]),
        "battery_updated_at": now * 1000,
        "sk": "",
        "sk_source": "",
        "sk_issued_at": 0,
        "created_at": now,
        "identity_version": IDENTITY_VERSION,
        "managed_by": "cprice",
        "device_catalog_version": str(
            load_device_catalog().get("catalog_version") or ""
        ),
    }
    prof.update(chosen)
    evolve_runtime_telemetry(prof, now * 1000)
    return prof


def _atomic_json_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _backup_existing(path: Path) -> None:
    """Keep a timestamped copy before a profile/session is replaced."""
    try:
        if path.is_file():
            stamp = time.strftime("%Y%m%d-%H%M%S")
            bak = path.with_name(path.name + f".bak-{stamp}")
            if not bak.exists():
                bak.write_bytes(path.read_bytes())
                logger.info("backed up %s -> %s", path.name, bak.name)
    except Exception:  # noqa: BLE001 - backup must never block the write
        logger.exception("could not back up %s", path)


def _write_profile(pf: Path, prof: dict[str, Any]) -> None:
    _atomic_json_write(pf, prof)


def save_profile(prof: dict[str, Any]) -> None:
    """Persist an updated profile for the CURRENT identity (no rotation).

    Used e.g. to restore the login-JWT-embedded SK after a historical
    403-triggered refresh left header SK out of sync with the token.
    """
    if not isinstance(prof, dict) or not prof.get("uuid"):
        raise ValueError("save_profile 需要带 uuid 的完整画像")
    _write_profile(profile_file(), prof)


def _valid_sk(value: Any) -> str:
    sk = str(value or "").strip()
    return sk if len(sk) > SK_MIN_LENGTH and not any(ch.isspace() for ch in sk) else ""


def _is_hex(value: Any, length: int) -> bool:
    return isinstance(value, str) and len(value) == length and bool(
        re.fullmatch(r"[0-9a-fA-F]+", value)
    )


def _catalog_by_trait() -> dict[str, dict[str, Any]]:
    return {
        str(item["device_trait"]): item
        for item in load_device_catalog()["devices"]
    }


def profile_problems(prof: dict[str, Any] | None) -> list[str]:
    """Return why *prof* cannot be reused; an empty list means it is stable."""
    if not isinstance(prof, dict):
        return ["profile 不是 JSON 对象"]
    problems: list[str] = []
    if prof.get("identity_version") != IDENTITY_VERSION:
        problems.append("identity_version 不是当前版本")
    if prof.get("managed_by") != "cprice":
        problems.append("managed_by 不是 cprice")

    for key, length in _IDENTITY_HEX_FIELDS.items():
        if not _is_hex(prof.get(key), length):
            problems.append(f"{key} 格式不正确")

    shumeiid = prof.get("shumeiid")
    fp = prof.get("shumeiid_fingerprint")
    ts = prof.get("shumeiid_ts")
    if not isinstance(ts, str) or not re.fullmatch(r"\d{14}", ts):
        problems.append("shumeiid_ts 格式不正确")
    if (
        not isinstance(shumeiid, str)
        or not isinstance(fp, str)
        or not isinstance(ts, str)
        or shumeiid != ts + fp
    ):
        problems.append("shumeiid 与时间戳/指纹不一致")

    if not _valid_sk(prof.get("sk")):
        problems.append("SK 缺失或格式非法")

    trait = str(prof.get("device_trait") or "")
    spec = _catalog_by_trait().get(trait)
    if spec is None:
        problems.append(f"机型 {trait!r} 不在设备规格库中")
    else:
        for key in SPEC_FIELDS:
            if prof.get(key) != spec.get(key):
                problems.append(f"机型字段 {key} 与规格库不一致")
                break

    install = prof.get("first_install_time")
    now_ms = int(time.time() * 1000)
    if isinstance(install, bool) or not isinstance(install, int):
        problems.append("first_install_time 缺失")
    elif not 0 < install <= now_ms:
        problems.append("first_install_time 超出范围")

    battery = prof.get("battery_level")
    if isinstance(battery, bool) or not isinstance(battery, (int, float)):
        problems.append("battery_level 缺失")
    elif not 0 <= float(battery) <= 100:
        problems.append("battery_level 超出范围")
    if prof.get("is_charging") not in (0, 1):
        problems.append("is_charging 格式不正确")
    if prof.get("telemetry_cpu_busy") not in (0, 1, 2, 3):
        problems.append("telemetry_cpu_busy 格式不正确")
    ram_mb = float(prof.get("ram_gb") or 0) * 1024.0
    mem = prof.get("mem_free_mb")
    if (isinstance(mem, bool) or not isinstance(mem, (int, float))
            or not 1 <= float(mem) <= ram_mb):
        problems.append("mem_free_mb 格式不正确")
    return problems


def _load_mint_module():
    sm_dir = app_root() / "backend" / "sk_mint"
    if not sm_dir.is_dir():
        return None
    assets = sm_dir / "assets"
    os.environ.setdefault("SZ_MINT_DIR", str(sm_dir))
    if assets.is_dir():
        os.environ.setdefault("SZ_SO", str(assets / "libszstone.so"))
        os.environ.setdefault("SZ_VFS", str(assets / "vfs.json"))
        os.environ.setdefault("SZ_POPEN", str(assets / "popen.json"))
        os.environ.setdefault("SZ_PROPS", str(assets / "props.json"))
    if str(sm_dir) not in sys.path:
        sys.path.insert(0, str(sm_dir))
    return importlib.import_module("mint")


def _identity_md5(ssaid: str, brand: str, vendor: str, model: str) -> tuple[str, str]:
    """复算 LF 身份摘要：md5(SSAID + dbra + dmf + dme) 的前后 16 位。"""
    raw = f"{ssaid}{brand}{vendor}{model}".encode("latin1", "ignore")
    digest = hashlib.md5(raw).hexdigest()
    return digest[:16], digest[16:32]


def _sk_arg_from_profile(prof: dict[str, Any] | None) -> bytes:
    """构造带设备参数的 /call ARG。

    硬件/安装身份字段固定：dbra/dme/dmf、ifaid/iaid、dmc、OAID、shumeiid。
    每次 mint 只轮换 tkuid；这是真机 ARG 中本来就每次随机的字段，也是
    朋友的实测方案里用于让 /call 返回新 SK 的轮换点。
    """
    if not isinstance(prof, dict) or not prof.get("uuid"):
        return b""

    uuid = str(prof.get("uuid"))
    brand = str(prof.get("device_brand") or "")
    model = str(prof.get("device_trait") or "")
    vendor = str(prof.get("device_brand") or "")
    oaid = str(prof.get("oaid") or "")
    shumeiid = str(prof.get("shumeiid") or "")
    tkuid = secrets.token_hex(8)
    dmc, _nmc = _identity_md5(uuid, brand, vendor, model)

    # libargs.setf 可以从空 buffer 逐步追加字段，不需要预置 dev_lfarg_0.bin。
    from backend.sk_mint import libargs

    buf = b""
    for name, value in (
        ("dbra", brand),
        ("dmf", vendor),
        ("dme", model),
        ("ifaid", uuid),
        ("iaid", uuid),
        ("dmc", dmc),
        ("bkv", oaid),
        ("smid", shumeiid),
        ("bssm", shumeiid),
        ("tkuid", tkuid),
        ("sk", ""),
    ):
        if value or name == "sk":
            buf = libargs.setf(buf, name, value)
    logger.info(
        "SK mint ARG: device=%s brand=%s uuid=%s dmc=%s rotate=tkuid(%s)",
        model, brand, uuid, dmc, tkuid,
    )
    return buf


def mint_sk_inprocess(prof: dict[str, Any] | None = None) -> str:
    """Mint an SK in this process. Native simulator crashes cannot be caught."""
    try:
        mint = _load_mint_module()
        if mint is None:
            return ""
        argbuf = _sk_arg_from_profile(prof)
        if argbuf:
            # native 会用 SZ_ANDROID_ID 现算 iaid/nmc/ncm/ncmn，必须和 ARG 一致。
            os.environ["SZ_ANDROID_ID"] = str(prof.get("uuid") or "")
        lfgen = importlib.import_module("lfgen")
        raw, _arg = lfgen.gen(argbuf)
        res = mint.call_call(raw)
        sk = _valid_sk(res.get("sk"))
        logger.info(
            "SK mint /call http=%s kind=%s sm=%s sk=%s",
            res.get("http"),
            "mint" if not res.get("sm") else "row",
            "yes" if res.get("sm") else "no",
            (sk[:10] + "…") if sk else "-",
        )
        if res.get("http") == 200 and not res.get("sm") and sk:
            return sk
    except Exception:  # noqa: BLE001 - mint failure must surface as an empty SK
        logger.exception("in-process SK mint failed")
        return ""
    return ""


def _mint_sk_subprocess(prof: dict[str, Any] | None = None) -> str:
    """Run the native Unicorn minter in a disposable child process.

    On some Windows PyInstaller builds the bundled Unicorn/DLL layer raises an
    access violation that terminates the process immediately.  Python cannot
    catch that, so frozen builds isolate minting here; a crashed child only
    makes this function return an empty SK while the desktop app stays alive.
    """
    try:
        timeout = float(os.environ.get("CPRICE_SK_MINT_TIMEOUT") or SK_MINT_TIMEOUT)
    except (TypeError, ValueError):
        timeout = SK_MINT_TIMEOUT
    timeout = max(5.0, min(timeout, 180.0))

    with tempfile.TemporaryDirectory(prefix="cprice-sk-mint-") as tmp:
        result_file = Path(tmp) / "result.json"
        env = os.environ.copy()
        env["CPRICE_SK_MINT_INPROCESS"] = "1"
        if isinstance(prof, dict) and prof.get("uuid"):
            env["CPRICE_SK_MINT_PROFILE_JSON"] = json.dumps(prof, separators=(",", ":"))
        kwargs: dict[str, Any] = {
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.PIPE,
            "timeout": timeout,
            "check": False,
        }
        if sys.platform.startswith("win"):
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.run(
                [sys.executable, SK_MINT_FLAG, str(result_file)],
                **kwargs,
            )
        except subprocess.TimeoutExpired:
            logger.warning("SK mint child timed out after %.1fs", timeout)
            return ""
        except Exception:  # noqa: BLE001 - launch failures also return empty
            logger.exception("could not launch SK mint child")
            return ""

        if proc.returncode != 0:
            code = proc.returncode
            code_u32 = code & 0xFFFFFFFF
            stderr_raw = getattr(proc, "stderr", b"") or b""
            stderr_tail = (
                stderr_raw.decode("utf-8", "replace").strip()[-400:]
                if isinstance(stderr_raw, (bytes, bytearray))
                else str(stderr_raw).strip()[-400:]
            )
            hint = ""
            if code_u32 == 0xC0000409:
                hint = " (Windows CFG/STATUS_STACK_BUFFER_OVERRUN; rebuild exe with GUARD_CF stripped)"
            if stderr_tail:
                logger.warning(
                    "SK mint child exited with code %s (0x%08X)%s; stderr=%s",
                    code, code_u32, hint, stderr_tail,
                )
            else:
                logger.warning(
                    "SK mint child exited with code %s (0x%08X)%s",
                    code, code_u32, hint,
                )
            return ""
        try:
            payload = json.loads(result_file.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - missing/corrupt child output
            logger.warning("SK mint child produced no valid result file")
            return ""
        sk = _valid_sk(payload.get("sk") if isinstance(payload, dict) else "")
        if not sk:
            logger.warning("SK mint child returned an empty SK")
        return sk


def write_mint_result(output: Path | str) -> bool:
    """Internal child-process entry point used by :mod:`run`."""
    out = Path(output)
    try:
        env_prof = json.loads(os.environ.get("CPRICE_SK_MINT_PROFILE_JSON") or "")
    except Exception:
        env_prof = None
    sk = mint_sk_inprocess(env_prof if isinstance(env_prof, dict) else None)
    payload = {"ok": bool(sk), "sk": sk}
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        temp = out.with_suffix(out.suffix + ".tmp")
        temp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(temp, out)
    except Exception:  # noqa: BLE001 - parent treats a missing file as failure
        logger.exception("could not write SK mint result")
        return False
    return bool(sk)


def mint_sk(prof: dict[str, Any] | None = None) -> str:
    """Mint a fresh SK, isolating native simulation in frozen builds."""
    if is_frozen() and os.environ.get("CPRICE_SK_MINT_INPROCESS") != "1":
        return _mint_sk_subprocess(prof)
    return mint_sk_inprocess(prof)


def _fresh_sk(prof: dict[str, Any]) -> str:
    sk = _valid_sk(mint_sk(prof))
    if not sk:
        prof["sk_source"] = "none"
        prof["sk_issued_at"] = 0
        return ""
    prof["sk"] = sk
    prof["sk_source"] = "mint"
    prof["sk_issued_at"] = int(time.time())
    return sk


def _sync_session_sk(sk: str, uuid: str) -> None:
    """Keep session.json in sync when the SK belongs to its current identity."""
    try:
        sf = session_file()
        if not sf.is_file():
            return
        state = json.loads(sf.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or str(state.get("uuid") or "") != uuid:
            return
        state["sk"] = sk
        identity = state.get("identity")
        if isinstance(identity, dict):
            identity["sk"] = sk
        _atomic_json_write(sf, state)
    except Exception:  # noqa: BLE001 - session sync must never break recovery
        logger.exception("could not sync SK into session.json")


def _reset_session_identity() -> None:
    """Drop identity-bound session fields after the profile was rotated.

    Only the phone number is kept so the next login can reuse it.  This makes
    sure the old ``uuid`` / ``oaid`` / ``shumeiid`` / ``skc`` never leak into a
    request made with the new device profile.
    """
    sf = session_file()
    if not sf.is_file():
        return
    try:
        state = json.loads(sf.read_text(encoding="utf-8"))
    except Exception:
        state = {}
    if not isinstance(state, dict):
        state = {}
    phone = str(state.get("phone") or "")
    keep: dict[str, Any] = {"phone": phone} if phone else {}
    try:
        _backup_existing(sf)
        _atomic_json_write(sf, keep)
    except Exception:  # noqa: BLE001 - profile rotation must still succeed
        logger.exception("could not clear stale session identity")


def refresh_sk(reason: str = "") -> str:
    """Mint a new SK for the existing identity after an HTTP 403.

    Returns the new SK, or "" when minting is unavailable or throttled.
    """
    now = time.time()
    pf = profile_file()
    key = str(pf)
    if now - _last_refresh_at.get(key, 0.0) < SK_REFRESH_COOLDOWN:
        return ""
    _last_refresh_at[key] = now
    try:
        prof = json.loads(pf.read_text(encoding="utf-8"))
    except Exception:
        return ""
    if not isinstance(prof, dict) or not prof.get("uuid"):
        return ""
    old = _valid_sk(prof.get("sk"))
    sk = _valid_sk(mint_sk(prof))
    if not sk or sk == old:
        logger.warning("SK refresh failed (%s)", reason or "-")
        return ""
    prof["sk"] = sk
    prof["sk_source"] = "mint"
    prof["sk_issued_at"] = int(now)
    prof["sk_refreshed_at"] = int(now)
    prof["sk_refresh_reason"] = str(reason or "")[:60]
    _write_profile(pf, prof)
    _sync_session_sk(sk, str(prof.get("uuid") or ""))
    logger.info("refreshed device SK (reason=%s)", reason or "-")
    return sk


def _core_identity_unusable(prof: dict[str, Any] | None) -> list[str]:
    """Only these problems justify rebuilding the device (loses login)."""
    if not isinstance(prof, dict):
        return ["profile 不是 JSON 对象"]
    problems: list[str] = []
    for key, length in _IDENTITY_HEX_FIELDS.items():
        if not _is_hex(prof.get(key), length):
            problems.append(f"{key} 格式不正确")
    fp = prof.get("shumeiid_fingerprint")
    ts = prof.get("shumeiid_ts")
    shumeiid = prof.get("shumeiid")
    if (not isinstance(ts, str) or not re.fullmatch(r"\d{14}", ts)
            or not isinstance(fp, str) or not isinstance(shumeiid, str)
            or shumeiid != ts + fp):
        problems.append("shumeiid 与时间戳/指纹不一致")
    if not _valid_sk(prof.get("sk")):
        problems.append("SK 缺失或格式非法")
    if not str(prof.get("device_trait") or ""):
        problems.append("device_trait 缺失")
    return problems


def _backfill_profile_meta(prof: dict[str, Any]) -> bool:
    """Fill non-identity metadata on a reused profile; never touch identity."""
    changed = False

    def _set(key: str, value: Any) -> None:
        nonlocal changed
        if prof.get(key) != value:
            prof[key] = value
            changed = True

    _set("identity_version", IDENTITY_VERSION)
    _set("managed_by", "cprice")
    if not prof.get("sk_source"):
        _set("sk_source", "existing")
    spec = _catalog_by_trait().get(str(prof.get("device_trait") or ""))
    if spec is not None:
        for key in SPEC_FIELDS:
            if key == "device_trait":
                continue
            if prof.get(key) in (None, ""):
                _set(key, spec[key])
        if not prof.get("device_catalog_version"):
            _set("device_catalog_version",
                 str(load_device_catalog().get("catalog_version") or ""))
    now = int(time.time())
    if not isinstance(prof.get("created_at"), int):
        _set("created_at", now)
    install = prof.get("first_install_time")
    if (isinstance(install, bool) or not isinstance(install, int)
            or not 0 < install <= now * 1000):
        _set("first_install_time", now * 1000)
    battery = prof.get("battery_level")
    if (isinstance(battery, bool) or not isinstance(battery, (int, float))
            or not 0 <= float(battery) <= 100):
        _set("battery_level", 80.0)
    if prof.get("is_charging") not in (0, 1):
        _set("is_charging", 0)
    if not isinstance(prof.get("battery_updated_at"), int):
        _set("battery_updated_at", now * 1000)
    changed = evolve_runtime_telemetry(prof, now * 1000) or changed
    return changed


def ensure_profile(force: bool = False,
                   spec: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return this install's device profile, creating + minting it if needed.

    An existing profile with usable core identity fields (uuid / OAID /
    shumeiid / SK) is ALWAYS reused, even if it is a legacy version: identity
    is never rotated automatically, so the login session survives upgrades.
    A brand-new identity is created only on first run, when core fields are
    unusable, or with ``force=True`` (the "重建设备身份" button).  The previous
    profile is backed up to ``.bak-*`` before replacement, and the file is
    only replaced after minting succeeds.
    """
    pf = profile_file()
    if not force and pf.is_file():
        try:
            prof = json.loads(pf.read_text(encoding="utf-8"))
        except Exception:
            prof = None
        core_problems = _core_identity_unusable(prof)
        if not core_problems:
            # NEVER rotate automatically: keep uuid/OAID/shumeiid/SK and the
            # login session bound to them. Only backfill metadata.
            if _backfill_profile_meta(prof):
                _write_profile(pf, prof)
                logger.info("backfilled profile metadata for %s (identity kept)",
                            prof.get("uuid"))
            soft = profile_problems(prof)
            if soft:
                logger.warning("keeping existing device identity %s despite: %s",
                               prof.get("uuid"), "; ".join(soft))
            return prof  # type: ignore[return-value]
        logger.warning("device identity unusable (%s); rebuilding",
                       "; ".join(core_problems))

    if pf.is_file():
        _backup_existing(pf)
    prof = new_profile(spec)
    sk = _fresh_sk(prof)
    if not sk:
        raise RuntimeError(
            "设备 SK 铸造失败：无法连接 /call 或铸造服务暂不可用。"
            "请检查网络后重试，或点击“重建设备身份”。数据目录："
            f"{data_dir()}"
        )
    # Mint first, persist second: no partial profile / embedded fallback.
    _write_profile(pf, prof)
    _reset_session_identity()
    logger.info(
        "generated new device identity %s (%s %s)",
        prof["uuid"],
        prof.get("device_brand"),
        prof.get("device_trait"),
    )
    return prof


def profile_info() -> dict[str, str]:
    """Masked device info for the UI (never expose the full SK)."""
    pf = profile_file()
    if not pf.is_file():
        return {}
    try:
        prof = json.loads(pf.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(prof, dict):
        return {}
    sk = str(prof.get("sk") or "")
    source = str(prof.get("sk_source") or ("mint" if sk else ""))
    return {
        "device_trait": str(prof.get("device_trait") or ""),
        "device_brand": str(prof.get("device_brand") or ""),
        "model_name": str(prof.get("model_name") or ""),
        "android_version": str(prof.get("android_version") or ""),
        "uuid": str(prof.get("uuid") or ""),
        "uuid_prefix": str(prof.get("uuid") or "")[:8],
        "sk_prefix": sk[:4],
        "sk_source": source,
        "sk_is_fallback": False,
        "sk_issued_at": prof.get("sk_issued_at") or 0,
        "created_at": prof.get("created_at"),
        "identity_version": prof.get("identity_version") or 0,
    }


__all__ = [
    "IDENTITY_VERSION", "SPEC_FIELDS", "load_device_catalog", "catalog_devices",
    "new_uuid", "new_oaid", "new_fingerprint", "new_profile",
    "mint_sk", "mint_sk_inprocess", "write_mint_result",
    "ensure_profile", "profile_info", "profile_problems", "refresh_sk",
    "save_profile", "evolve_runtime_telemetry", "runtime_telemetry_fields",
]
