#!/usr/bin/env python3
"""一键生成全新的 5.72.0 设备参数（不联网、不发短信）。

做的事：
  1. 生成新的 uuid / OAID / shumeiid 指纹（机型默认 KB2000）
  2. 用 sk_mint 铸一枚该设备的 SK
  3. 写入 device/device_profile.json
  4. 清空 device/login_state.json（下次登录会用全新 skc/adi/ltk/shumeiid）
  5. 旧 session.json 归档到 device/sessions/，避免误用

用法：
  python new_device.py
  python new_device.py --model KB2000 --brand OnePlus --android 14 \
      --build-id UKQ1.230924.001
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path("/Users/llq/开发/Project/Python/getMoney")
SDK = ROOT / "6.3.0" / "dist" / "dewu_sdk_630"
DEV = ROOT / "5.72.0" / "device"
for p in (str(HERE), str(SDK)):
    if p not in sys.path:
        sys.path.insert(0, p)

from dewu.scripts.gen_device_profile import gen_profile  # noqa: E402


def mint_sk():
    ledger = Path("/tmp") / ("sk_mint_%d.jsonl" % int(time.time()))
    cmd = [sys.executable, str(SDK / "sk_mint" / "mint.py"),
           "--n", "1", "--ledger", str(ledger)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    if proc.returncode != 0 or not ledger.is_file():
        raise SystemExit("sk_mint 失败:\n%s\n%s" % (proc.stdout[-500:], proc.stderr[-500:]))
    line = ledger.read_text(encoding="utf-8").splitlines()[0]
    rec = json.loads(line)
    if rec.get("kind") != "MINT" or not rec.get("sk"):
        raise SystemExit("sk_mint 未产出 MINT: %s" % line[:200])
    return rec["sk"], rec


def archive_session():
    src = DEV / "session.json"
    if not src.is_file():
        return None
    old = json.loads(src.read_text(encoding="utf-8"))
    uuid = str(old.get("uuid") or "unknown")
    dst_dir = DEV / "sessions"
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / ("session_%s_%s.json" % (uuid, time.strftime("%Y%m%d_%H%M%S")))
    dst.write_bytes(src.read_bytes())
    src.unlink()
    return dst


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="KB2000")
    ap.add_argument("--brand", default="OnePlus")
    ap.add_argument("--android", default="14")
    ap.add_argument("--build-id", default="UKQ1.230924.001")
    ap.add_argument("--profile", default=str(DEV / "device_profile.json"))
    ap.add_argument("--state", default=str(DEV / "login_state.json"))
    a = ap.parse_args()

    DEV.mkdir(parents=True, exist_ok=True)
    profile = gen_profile(
        device_trait=a.model, device_brand=a.brand,
        android_version=str(a.android), build_id=a.build_id,
    )
    sk, rec = mint_sk()
    profile["sk"] = sk
    Path(a.profile).write_text(json.dumps(profile, ensure_ascii=False, indent=2),
                               encoding="utf-8")
    Path(a.state).write_text("{}", encoding="utf-8")
    old = archive_session()

    print("=== 新设备参数 ===")
    print("  uuid        :", profile["uuid"])
    print("  oaid        :", profile["oaid"][:16] + "...")
    print("  fingerprint :", profile["shumeiid_fingerprint"])
    print("  sk          :", sk[:20] + "...")
    print("  sk_mint     :", rec.get("kind"), "http=%s code=%s" % (rec.get("http"), rec.get("c")))
    print("  profile     :", a.profile)
    print("  state       : 已清空")
    if old:
        print("  旧 session  : 已归档 ->", old)
    print("\n下一步（新号登录）：")
    print("  python login572.py send   --phone <新手机号>")
    print("  python login572.py submit --phone <新手机号> --code <验证码>")
    return 0


if __name__ == "__main__":
    sys.exit(main())
