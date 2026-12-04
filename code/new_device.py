#!/usr/bin/env python3
"""一键生成全新的 CPrice 设备身份（联网铸造 SK）。

做的事：
  1. 从 backend/device_catalog.json 选择一台完整真实机型
  2. 全新生成 uuid / OAID / Shumei 指纹 / 首装时间 / 电池遥测
  3. 在线铸造该设备专属 SK（失败则整体失败，不回退内置 SK）
  4. 写入 device_profile.json，并清空旧登录会话

用法：
  python new_device.py                     # 按权重随机机型
  python new_device.py --model PJD110     # 指定规格库中的机型
  python new_device.py --data-dir D:\\tmp  # 指定输出目录
"""
import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
_APP = HERE.parent
if not (_APP / "backend" / "identity.py").is_file():
    _APP = _APP / "CPrice"
if str(_APP) not in sys.path:
    sys.path.insert(0, str(_APP))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", help="规格库中的 device_trait（默认按权重随机）")
    ap.add_argument("--data-dir", help="数据目录（默认 CPrice 用户数据目录）")
    ap.add_argument("--json", action="store_true", help="输出完整 profile JSON")
    a = ap.parse_args()

    if a.data_dir:
        os.environ["CPRICE_DATA_DIR"] = str(Path(a.data_dir).expanduser())

    from backend import identity
    from backend.paths import data_dir, profile_file

    spec = None
    if a.model:
        spec = {d["device_trait"]: d for d in identity.catalog_devices()}.get(a.model)
        if spec is None:
            known = ", ".join(sorted(d["device_trait"] for d in identity.catalog_devices()))
            raise SystemExit("规格库中没有机型 %r。可选：%s" % (a.model, known))

    # 先铸造 SK、成功后才落盘；失败时不会留下半成品身份。
    prof = identity.ensure_profile(force=True, spec=spec)

    sk = str(prof.get("sk") or "")
    print("=== 新设备身份 ===")
    print("  uuid        :", prof["uuid"])
    print("  oaid        :", prof["oaid"][:16] + "...")
    print("  shumeiid    :", prof["shumeiid"][:14] + "...")
    print("  机型        :", prof.get("device_brand"), prof.get("device_trait"))
    print("  系统        : Android", prof.get("android_version"),
          "/", prof.get("build_id"))
    print("  屏幕        : %sx%s @ %s dpi" % (
        prof.get("screen_width"), prof.get("screen_height"), prof.get("screen_dpi")))
    print("  SoC/内存    :", prof.get("soc"), "%sGB/%sGB" % (
        prof.get("ram_gb"), prof.get("storage_gb")))
    print("  SK          :", sk[:20] + "..." if sk else "（缺失）")
    print("  数据目录    :", data_dir())
    print("  profile     :", profile_file())
    if a.json:
        print(json.dumps(prof, ensure_ascii=False, indent=2))
    print("\n下一步：打开 CPrice 重新登录即可（旧会话已清空）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
