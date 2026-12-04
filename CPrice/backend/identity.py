"""First-run device identity provisioning.

Each fresh install gets a brand-new device identity (uuid / oaid / shumeiid
fingerprint + device specs) and a freshly minted SK token, so multiple users
never share one device fingerprint.  The minted identity is persisted in the
user data dir and reused for later logins (device must stay stable for the
login session, edk is derived from uuid+oaid).

SK minting needs network access to https://dav.dewu.com/call (one request per
install).  If it fails we fall back to the SK shipped in the bundled template
``device/device_profile.json`` so login can still proceed.
"""
from __future__ import annotations

import importlib
import json
import logging
import os
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from .paths import app_root, data_dir, is_frozen, profile_file

logger = logging.getLogger(__name__)

SK_MIN_LENGTH = 40
SK_MINT_FLAG = "--mint-sk-json"
SK_MINT_TIMEOUT = 60.0

# Last-resort SK used when /call minting is unavailable and no local template
# exists. This is a generic bootstrap token, not account/session identity.  It
# keeps first-run login usable in offline/frozen environments while fresh
# installs normally mint their own SK.
GENERIC_FALLBACK_SK = (
    "9U76DJ8Y72PwGWYOgnFrk8tuzpoxn2y5UI8qYrpTekfv0xAlSqKVtf670RTN3EZdI2e3"
    "xMoM9yelrDqWv1Ohd6FpVj1y"
)

# Curated, internally consistent device specs (screen / battery / SoC / RAM must
# agree with the model, otherwise risk control sees an impossible device).
DEVICE_SPECS: list[dict[str, Any]] = [
    {
        "device_trait": "KB2000", "device_brand": "OnePlus",
        "model_name": "OnePlus 8T", "android_version": "14",
        "build_id": "UKQ1.230924.001", "release_year": 2020,
        "screen_width": 1080, "screen_height": 2400, "screen_dpi": 420,
        "screen_density": 2.625, "screen_ppi": 402, "battery_mah": 4500,
        "soc": "SM8250", "ram_gb": 12, "storage_gb": 256,
    },
    {
        "device_trait": "PJD110", "device_brand": "OnePlus",
        "model_name": "OnePlus 12", "android_version": "14",
        "build_id": "UKQ1.231003.002", "release_year": 2024,
        "screen_width": 1440, "screen_height": 3168, "screen_dpi": 560,
        "screen_density": 3.5, "screen_ppi": 510, "battery_mah": 5400,
        "soc": "SM8650", "ram_gb": 16, "storage_gb": 512,
    },
    {
        "device_trait": "23127PN0CC", "device_brand": "Xiaomi",
        "model_name": "Xiaomi 14", "android_version": "14",
        "build_id": "UKQ1.230804.001", "release_year": 2023,
        "screen_width": 1200, "screen_height": 2670, "screen_dpi": 480,
        "screen_density": 3.0, "screen_ppi": 460, "battery_mah": 4610,
        "soc": "SM8650", "ram_gb": 12, "storage_gb": 256,
    },
    {
        "device_trait": "2211133C", "device_brand": "Xiaomi",
        "model_name": "Xiaomi 13", "android_version": "14",
        "build_id": "UKQ1.230804.001", "release_year": 2022,
        "screen_width": 1080, "screen_height": 2400, "screen_dpi": 440,
        "screen_density": 2.75, "screen_ppi": 419, "battery_mah": 4500,
        "soc": "SM8550", "ram_gb": 8, "storage_gb": 256,
    },
    {
        "device_trait": "23113RKC6C", "device_brand": "Redmi",
        "model_name": "Redmi K70", "android_version": "14",
        "build_id": "UKQ1.230804.001", "release_year": 2023,
        "screen_width": 1440, "screen_height": 3200, "screen_dpi": 560,
        "screen_density": 3.5, "screen_ppi": 526, "battery_mah": 5000,
        "soc": "SM8550", "ram_gb": 12, "storage_gb": 256,
    },
    {
        "device_trait": "SM-S911B", "device_brand": "samsung",
        "model_name": "SM-S911B", "android_version": "14",
        "build_id": "UP1A.231005.007", "release_year": 2023,
        "screen_width": 1080, "screen_height": 2340, "screen_dpi": 450,
        "screen_density": 2.8125, "screen_ppi": 425, "battery_mah": 3900,
        "soc": "SM8550", "ram_gb": 8, "storage_gb": 256,
    },
    {
        "device_trait": "SM-S921B", "device_brand": "samsung",
        "model_name": "SM-S921B", "android_version": "14",
        "build_id": "UP1A.231005.007", "release_year": 2024,
        "screen_width": 1080, "screen_height": 2340, "screen_dpi": 450,
        "screen_density": 2.8125, "screen_ppi": 416, "battery_mah": 4000,
        "soc": "SM8650", "ram_gb": 8, "storage_gb": 256,
    },
    {
        "device_trait": "Pixel 7", "device_brand": "Google",
        "model_name": "Pixel 7", "android_version": "14",
        "build_id": "AP2A.240905.003", "release_year": 2022,
        "screen_width": 1080, "screen_height": 2400, "screen_dpi": 420,
        "screen_density": 2.625, "screen_ppi": 416, "battery_mah": 4355,
        "soc": "Tensor G2", "ram_gb": 8, "storage_gb": 128,
    },
    {
        "device_trait": "Pixel 8", "device_brand": "Google",
        "model_name": "Pixel 8", "android_version": "14",
        "build_id": "AP2A.240905.003", "release_year": 2023,
        "screen_width": 1080, "screen_height": 2400, "screen_dpi": 420,
        "screen_density": 2.625, "screen_ppi": 428, "battery_mah": 4575,
        "soc": "Tensor G3", "ram_gb": 8, "storage_gb": 128,
    },
    {
        "device_trait": "BVL-AN00", "device_brand": "HONOR",
        "model_name": "BVL-AN00", "android_version": "14",
        "build_id": "HONORBVL-AN00 8.0.0.130", "release_year": 2024,
        "screen_width": 1264, "screen_height": 2800, "screen_dpi": 480,
        "screen_density": 3.0, "screen_ppi": 453, "battery_mah": 5450,
        "soc": "SM8650", "ram_gb": 12, "storage_gb": 256,
    },
]


def new_uuid() -> str:
    return secrets.token_bytes(8).hex()


def new_oaid() -> str:
    return secrets.token_bytes(16).hex().upper() + secrets.token_bytes(16).hex()


def new_fingerprint() -> str:
    return secrets.token_bytes(24).hex()


def new_profile(spec: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a brand-new, internally consistent device profile (SK filled later)."""
    spec = dict(spec or secrets.choice(DEVICE_SPECS))
    now = time.time()
    ts = time.strftime("%Y%m%d%H%M%S", time.localtime(now))
    fp = new_fingerprint()
    prof: dict[str, Any] = {
        "uuid": new_uuid(),
        "oaid": new_oaid(),
        "shumeiid_fingerprint": fp,
        "shumeiid_ts": ts,
        "shumeiid": ts + fp,
        "first_install_time": int((now - secrets.randbelow(20 * 24 * 3600)) * 1000),
        "battery_level": round(35.0 + secrets.randbelow(610) / 10.0, 1),
        "is_charging": secrets.choice([0, 0, 0, 1]),
        "battery_updated_at": int(now * 1000),
        "sk": "",
        "sk_source": "",
        "created_at": int(now),
        "identity_version": 1,
        "managed_by": "cprice",
    }
    prof.update(spec)
    return prof


def _write_profile(pf: Path, prof: dict[str, Any]) -> None:
    pf.parent.mkdir(parents=True, exist_ok=True)
    tmp = pf.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(prof, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, pf)


def _normalize_profile(prof: dict[str, Any]) -> bool:
    """Backfill fields used by login572 for profiles created by older builds."""
    changed = False
    fp = str(prof.get("shumeiid_fingerprint") or "")
    shumeiid = str(prof.get("shumeiid") or "")
    if not fp:
        # shumeiid = 14-digit timestamp + 48-hex fingerprint
        fp = shumeiid[14:] if len(shumeiid) >= 62 else new_fingerprint()
        prof["shumeiid_fingerprint"] = fp
        changed = True
    if not shumeiid:
        ts = str(prof.get("shumeiid_ts") or "")
        if not ts:
            ts = time.strftime("%Y%m%d%H%M%S", time.localtime())
            prof["shumeiid_ts"] = ts
        prof["shumeiid"] = ts + fp
        changed = True
    if not prof.get("shumeiid_ts"):
        prof["shumeiid_ts"] = shumeiid[:14]
        changed = True

    # Older profiles may only carry uuid/oaid/sk.  Fill a coherent handset spec.
    if not all(prof.get(k) for k in ("device_trait", "device_brand", "android_version", "build_id")):
        spec = next(
            (item for item in DEVICE_SPECS if item["device_trait"] == prof.get("device_trait")),
            DEVICE_SPECS[0],
        )
        for k, v in spec.items():
            if not prof.get(k):
                prof[k] = v
                changed = True

    if prof.get("sk") and not prof.get("sk_source"):
        # Legacy profile: we cannot prove whether this SK was minted or copied.
        prof["sk_source"] = "existing"
        changed = True
    if prof.get("managed_by") != "cprice":
        prof["managed_by"] = "cprice"
        changed = True
    if not prof.get("identity_version"):
        prof["identity_version"] = 1
        changed = True
    return changed


def _valid_sk(value: Any) -> str:
    sk = str(value or "").strip()
    return sk if len(sk) > SK_MIN_LENGTH and not any(ch.isspace() for ch in sk) else ""


def template_sk() -> str:
    """Return an override/template SK, then the built-in bootstrap SK.

    The bundled ``device_profile.json`` must never be required for startup:
    device data is intentionally excluded from Git and may not exist in a
    PyInstaller build.  Without the final built-in fallback, any Windows mint
    failure leaves first-run users with no SK at all.
    """
    env_sk = _valid_sk(os.environ.get("CPRICE_FALLBACK_SK"))
    if env_sk:
        return env_sk
    for cand in (
        app_root() / "device" / "device_profile.json",
        app_root().parent / "device" / "device_profile.json",
    ):
        try:
            if cand.is_file():
                sk = _valid_sk(json.loads(cand.read_text(encoding="utf-8")).get("sk"))
                if sk:
                    return sk
        except Exception:
            continue
    return _valid_sk(GENERIC_FALLBACK_SK)


def _load_mint_module():
    sm_dir = app_root() / "backend" / "sk_mint"
    if not sm_dir.is_dir():
        return None
    if str(sm_dir) not in sys.path:
        sys.path.insert(0, str(sm_dir))
    return importlib.import_module("mint")


def mint_sk_inprocess() -> str:
    """Mint an SK in this process. Native simulator crashes cannot be caught."""
    try:
        mint = _load_mint_module()
        if mint is None:
            return ""
        lfgen = importlib.import_module("lfgen")
        raw, _arg = lfgen.gen(b"")
        res = mint.call_call(raw)
        sk = _valid_sk(res.get("sk"))
        if res.get("http") == 200 and not res.get("sm") and sk:
            return sk
    except Exception:  # noqa: BLE001 - mint failures must fall back to template SK
        logger.exception("in-process SK mint failed")
        return ""
    return ""


def _mint_sk_subprocess() -> str:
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
        kwargs: dict[str, Any] = {
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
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
        except Exception:  # noqa: BLE001 - launch failures also fall back
            logger.exception("could not launch SK mint child")
            return ""

        if proc.returncode != 0:
            logger.warning("SK mint child exited with code %s", proc.returncode)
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
    sk = mint_sk_inprocess()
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


def mint_sk() -> str:
    """Mint a fresh SK, isolating native simulation in frozen builds."""
    if is_frozen() and os.environ.get("CPRICE_SK_MINT_INPROCESS") != "1":
        return _mint_sk_subprocess()
    return mint_sk_inprocess()


def _fresh_sk(prof: dict[str, Any]) -> str:
    sk = _valid_sk(mint_sk())
    if sk:
        prof["sk_source"] = "mint"
        return sk
    sk = template_sk()
    prof["sk_source"] = "template" if sk else "none"
    return sk


def ensure_profile(force: bool = False) -> dict[str, Any]:
    """Return this install's device profile, creating + minting it on first run.

    Existing installations keep their uuid/oaid (and therefore their login
    session).  Only a fresh install, a corrupt profile, or an explicit
    ``force=True`` (the "重建设备身份" button) creates a brand-new identity.
    """
    pf = profile_file()
    if pf.is_file() and not force:
        try:
            prof = json.loads(pf.read_text(encoding="utf-8"))
        except Exception:
            prof = {}
        if isinstance(prof, dict) and prof.get("uuid") and prof.get("oaid"):
            changed = _normalize_profile(prof)
            if not prof.get("sk") or len(str(prof.get("sk"))) <= 40:
                prof["sk"] = _fresh_sk(prof)
                changed = True
            if changed:
                _write_profile(pf, prof)
            return prof

    prof = new_profile()
    prof["sk"] = _fresh_sk(prof)
    if not prof["sk"]:
        raise RuntimeError(
            "设备 SK 初始化失败：/call 铸造不可用且未找到内置模板 SK。"
            "请检查网络后重试，或点击“重建设备身份”。数据目录："
            f"{data_dir()}"
        )
    _write_profile(pf, prof)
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
    sk = str(prof.get("sk") or "")
    return {
        "device_trait": str(prof.get("device_trait") or ""),
        "device_brand": str(prof.get("device_brand") or ""),
        "uuid": str(prof.get("uuid") or ""),
        "uuid_prefix": str(prof.get("uuid") or "")[:8],
        "sk_prefix": sk[:4],
        "sk_source": str(prof.get("sk_source") or ("existing" if sk else "")),
        "created_at": prof.get("created_at"),
    }


__all__ = [
    "DEVICE_SPECS", "new_uuid", "new_oaid", "new_fingerprint", "new_profile",
    "mint_sk", "mint_sk_inprocess", "write_mint_result", "template_sk",
    "ensure_profile", "profile_info",
]
