#!/usr/bin/env python3
"""5.72.0 封控自愈：业务请求 485 -> app_call 拉题 -> 识别 -> app_verify -> 重试业务。

题型全走 6.3.0 的 captcha 模块（type 0/1 滑块、2 旋转、3 顺序点选、5 识别拖动）；
type=5 的提示词理解用 DeepSeek 多模态兜底（配置在 ~/.config/dewu-captcha/vlm.json）。

用法：
  python captcha_pass.py --spu 1237506 --sku 601597140
  python captcha_pass.py --spu 1237506 --sku 601597140 --vlm force --cool 45
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path("/Users/llq/开发/Project/Python/getMoney")
SDK = ROOT / "6.3.0" / "dist" / "dewu_sdk_630"
for p in (str(HERE), str(SDK)):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ.setdefault("SZ_RT_DUMP", str(SDK / "data" / "runtime_dump"))

from dewu572.client import Session  # noqa: E402
from dewu572 import api  # noqa: E402
from captcha.api import app_call  # noqa: E402
from captcha.flow import solve_challenge  # noqa: E402
from captcha.models import parse_challenge, verify_succeeded  # noqa: E402
from captcha.vlm import VlmConfig, local_config_path  # noqa: E402

DEVICE = {
    "a": "1", "bcn": "dewu",
    "bav": "5.72.0", "bcv": "1.3.1.250613", "webp": "1",
    "nabi": "arm64-v8a", "dhw": "qcom",
    "dsb": "4296", "iaid": "152ccbca2a112f3b", "mf": "3,1,0,0",
    "lism": "0", "lisr": "0", "lish": "0", "bssm": "",
    "dtu": "myapp", "lang": "zh", "platform": "android",
}


def device_from_profile(path):
    """Build captcha device parameters from the actual install profile."""
    prof = json.loads(Path(path).read_text(encoding="utf-8"))
    from login572 import captcha_dss, hardware_hint, profile_device_hints

    for key in ("device_trait", "device_brand", "soc", "uuid"):
        if not prof.get(key):
            raise SystemExit(f"设备画像缺少 {key}：{path}")
    dev = {
        "dme": prof["device_trait"],
        "dbra": prof["device_brand"],
        "dss": captcha_dss(prof),
        "dhw": hardware_hint(prof["soc"]),
        "iaid": prof["uuid"],
    }
    # 按当前画像机型独立计算浏览器指纹（GPU/内存/屏幕/UA）。
    dev.update(profile_device_hints(prof))
    return dev


def business(session, spu, sku):
    r = api.query_sku_price_list(session, spu, sku)
    body = r["body"] if isinstance(r["body"], dict) else {}
    return r, body


def run(out_dir, session, spu, sku, vlm_mode, device, retry_waits=(0, 60)):
    session_dir = out_dir / "captcha_runs" / time.strftime("%Y%m%d_%H%M%S")
    session_dir.mkdir(parents=True, exist_ok=True)

    r, body = business(session, spu, sku)
    print("[1] business http=%s code=%s" % (r["http"], body.get("code")))
    (session_dir / "business_before.json").write_text(
        json.dumps(r, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    if body.get("code") == 200:
        print("    no captcha needed")
        return 0

    data = body.get("data") or {}
    sid = data.get("sessionId") or data.get("sessionID")
    if not sid:
        print("    not a 485 body: %s" % json.dumps(body, ensure_ascii=False)[:300])
        return 2
    sk = session.headers.get("SK") or session.headers.get("sk") or ""
    print("    sessionId=%s... type_hint=%s" % (sid[:16], data.get("type")))

    ua = _ua(session)
    device["app_ua"] = ua
    resp, info = app_call(sid, sk, device, no=str(data.get("no") or "1"),
                          type_value=str(data.get("type") or "0"), ua=ua)
    (session_dir / "app_call.json").write_text(
        json.dumps(resp, ensure_ascii=False, indent=1), encoding="utf-8")
    if resp.get("code") != 1:
        print("[2] app_call failed: %s" % json.dumps(resp, ensure_ascii=False)[:300])
        return 3
    ch = parse_challenge(resp)
    print("[2] challenge type=%s(%s) no=%s" % (ch.type, ch.type_name, ch.raw.get("no")))

    result = solve_challenge(ch, sk=sk, device=device, submit=True,
                             user_id=str(device.get("userid") or ""),
                             workdir=session_dir / "challenge",
                             vlm_mode=vlm_mode,
                             vlm_config=vlm_config_for(vlm_mode),
                             ua=ua)
    vr = result.response or {}
    print("[3] verify code=%s msg=%s d=%d chars target=%s"
          % (vr.get("code"), vr.get("msg"), result.d_len,
             (result.page or {}).get("target_index")))
    (session_dir / "result.json").write_text(
        json.dumps(result.public(full_d=True), ensure_ascii=False, indent=1), encoding="utf-8")
    if not verify_succeeded(vr):
        return 4

    r2, body2 = {}, {}
    for attempt, wait in enumerate(retry_waits, 1):
        if wait:
            print("    cooldown %ds before retry" % wait)
            time.sleep(wait)
        r2, body2 = business(session, spu, sku)
        code = body2.get("code")
        print("[4] retry business #%d http=%s code=%s" % (attempt, r2["http"], code))
        if code == 200:
            break
        if code not in (403, 485):
            break
    (session_dir / "business_after.json").write_text(
        json.dumps(r2, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    if body2.get("code") == 200:
        return 0
    if body2.get("code") == 403:
        print("    403 = 请求已拒绝（频率风控），冷却 90s 后再跑即可")
    return 5


def vlm_config_for(mode):
    if mode == "off":
        return VlmConfig()
    path = local_config_path()
    return VlmConfig.from_env(config_path=path if path.is_file() else None)


def _ua(session):
    return session.headers.get("User-Agent", "")


def load_session(path, profile_path):
    p = Path(path)
    if p.suffix == ".json" and "session" in p.name:
        return Session.from_device(str(p), str(profile_path))
    return Session.from_request_file(str(p))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", default=str(ROOT / "5.72.0" / "device" / "session.json"),
                    help="device/session.json 或 5.72.0 请求文件")
    ap.add_argument("--profile", default=str(ROOT / "5.72.0" / "device" / "device_profile.json"))
    ap.add_argument("--spu", type=int, default=1237506)
    ap.add_argument("--sku", type=int, default=601597140)
    ap.add_argument("--vlm", choices=("auto", "off", "force"), default="auto")
    ap.add_argument("--device", help="额外覆盖的 captcha 设备参数 JSON（可选）")
    ap.add_argument("--cool", type=int, default=0, help="开跑前先冷却多少秒")
    ap.add_argument("--retry-wait", default="0,60",
                    help="验证成功后重试业务的冷却序列（秒，逗号分隔），默认 0,60")
    ap.add_argument("--out", default=str(ROOT / "5.72.0"), help="结果落盘根目录")
    a = ap.parse_args()

    if a.cool:
        print("[0] cool %ds" % a.cool)
        time.sleep(a.cool)
    device = dict(DEVICE)
    device.update(device_from_profile(a.profile))
    if a.device:
        device.update(json.loads(Path(a.device).read_text(encoding="utf-8")))
    session = load_session(a.session, a.profile)
    waits = [int(x) for x in a.retry_wait.split(",") if x.strip()]
    return run(Path(a.out), session, a.spu, a.sku, a.vlm, device, tuple(waits))


if __name__ == "__main__":
    sys.exit(main())
