
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from .api import app_call
from .business import BusinessIdentity, extract_sid_485, extract_type_485, send_captcha
from .constants import DEFAULT_PHONE, app_ua_for_device
from .errors import CaptchaError, RiskControlError
from .flow import solve_challenge
from .models import parse_challenge, verify_succeeded
from .vlm import VlmConfig, local_config_path


def _device(path: str | None) -> dict:
    if not path:
        return {}
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _write(path: str, obj) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def _int_list(value: str | None) -> list[int] | None:
    if not value:
        return None
    return [int(part.strip()) for part in value.split(",") if part.strip()]


def _word_list(value: str | None) -> list[str] | None:
    if not value:
        return None
    return [part.strip() for part in value.replace("，", ",").split(",") if part.strip()]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="得物验证码：滑块 / 旋转 / 顺序点选 / 识别拖动")
    p.add_argument("--phone", default=os.environ.get("DEWU_PHONE", DEFAULT_PHONE),
                   help=f"手机号（默认 {DEFAULT_PHONE}）")
    p.add_argument("--cc", type=int, default=86, help="国家码，默认 86")
    p.add_argument("--sk", default=os.environ.get("DEWU_SK", ""), help="sk 令牌；也可用 DEWU_SK")
    p.add_argument("--session", help="已有 485 sessionId；给了就不再发 sendCaptcha")
    p.add_argument("--type", dest="type_value",
                   choices=("0", "1", "2", "3", "5"),
                   help="app_call 请求题型；实际题型以服务端返回为准")
    p.add_argument("--response", help="直接读取 app_call 响应 JSON 文件")
    p.add_argument("--device", help="设备画像 JSON")
    p.add_argument("--workdir", default="captcha_runs", help="题目/结果落盘目录")
    p.add_argument("--target-index", type=int,
                   help="识别拖动题候选序号（通常 0-4），跳过自动识别")
    p.add_argument("--rel", type=float, help="旋转题相对角（度），跳过自动估角")
    p.add_argument("--click-order",
                   help="顺序点选题点击顺序，如 5,2,3,1（0..5，从左上到右下）")
    p.add_argument("--prompt-words",
                   help="顺序点选题提示词，如 火车,汽车,自行车,马；跳过 OCR")
    p.add_argument("--attempts", type=int, default=2, help="失败后最多尝试次数，默认 2")
    p.add_argument("--no-submit", action="store_true", help="只生成 d/明文，不提交 app_verify")
    p.add_argument("--headful", action="store_true", help="显示 Chromium 窗口")
    p.add_argument("--native-drag", action="store_true",
                   help="用原生 CDP 触摸而不是页面内合成触摸（调试用，速度较慢）")
    p.add_argument("--one-stage", action="store_true",
                   help="滑块改回单段拖动（调试用；默认两段，单段更容易被判请求异常）")
    p.add_argument("--two-stage", action="store_true",
                   help="兼容旧参数；滑块默认已经是先短拖再重拖的两段轨迹")
    p.add_argument("--drag-steps", type=int,
                   help="手势采样步数；默认滑块 44、旋转 36、识别拖动 180")
    p.add_argument("--synth-interval-ms", type=int,
                   help="页面内合成触摸每步间隔，默认滑块 18ms、旋转 6ms、识别拖动 9ms")
    p.add_argument("--d-source", choices=("auto", "page", "offline"), default="auto",
                   help="d 来源：auto=滑块/旋转用页面载荷离线重封、其他题型用页面 d；"
                        "page=强制页面 VM 生成；offline=强制离线重封")
    p.add_argument("--vlm", choices=("auto", "off", "force"), default="auto",
                   help="识别拖动多模态兜底：auto=CV 低置信才调用、off=关闭、force=强制调用")
    p.add_argument("--vlm-provider", choices=("auto", "deepseek", "custom"),
                   default=None,
                   help="多模态服务：auto=有 DeepSeek key 时用 DeepSeek，否则 custom")
    p.add_argument("--vlm-config",
                   help="多模态 JSON 配置；默认读取 ~/.config/dewu-captcha/vlm.json")
    p.add_argument("--vlm-base-url",
                   help="OpenAI 兼容 base_url（DeepSeek 默认 https://api.deepseek.com）")
    p.add_argument("--vlm-model",
                   help="模型名（DeepSeek 默认 deepseek-flash）")
    p.add_argument("--vlm-timeout", type=float, help="多模态请求超时秒数（默认 20）")
    p.add_argument("--transport", choices=("curl", "urllib"), default="curl")
    p.add_argument("--json", action="store_true", help="输出完整 JSON")
    p.add_argument("--full-d", action="store_true",
                   help="结果里保留明文 d（默认只显示长度）")
    p.add_argument("--out", help="结果 JSON 路径")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.session is not None and not args.session.strip():
        print("[!] --session 不能为空；不会回退到发送短信", file=sys.stderr)
        return 2
    dev = _device(args.device)
    # CPrice 业务链路是 5.72.0：sendCaptcha/app_call/app_verify 的 bav 与
    # app_version 必须一致，不能一个 5.83 一个 5.72（设备 JSON 可显式覆盖）。
    dev.setdefault("app_version", "5.72.0")
    dev.setdefault("bav", dev["app_version"])
    # 设备身份字段必须由 --device JSON 提供（完整画像），缺失直接报错；
    # 严禁静默回退写死的 KB2000——回退设备与业务请求矛盾必被判失败。
    missing = [k for k in ("dme", "dbra", "dss", "iaid", "android_version",
                           "build_id") if not str(dev.get(k) or "").strip()]
    if missing:
        print("[!] --device 设备 JSON 缺少 %s；请提供完整设备画像"
              "（不回退 KB2000）" % ", ".join(missing), file=sys.stderr)
        return 2
    dev.setdefault("device_trait", dev["dme"])
    dev.setdefault("device_brand", dev["dbra"])
    # app_call 与 app_verify 同 UA（跟随设备画像，不写死 KB2000）。
    cli_ua = str(dev.get("app_ua") or "").strip() or app_ua_for_device(dev)
    sk = args.sk or str(dev.get("sk") or "")
    if not sk:
        raise SystemExit("缺少 --sk（或环境变量 DEWU_SK）")
    if args.vlm == "off" and not (args.vlm_config or args.vlm_base_url
                                  or args.vlm_model):
        vlm_config = VlmConfig()
    else:
        config_path = args.vlm_config
        if not config_path:
            default_path = local_config_path()
            if default_path.is_file():
                config_path = default_path
        try:
            vlm_config = VlmConfig.from_env(
                config_path=config_path,
                base_url=args.vlm_base_url,
                model=args.vlm_model,
                timeout=args.vlm_timeout,
                provider=args.vlm_provider,
            )
        except CaptchaError as exc:
            print(f"[!] {exc}", file=sys.stderr)
            return 2
    if args.vlm == "force" and not vlm_config.configured:
        print(f"[!] --vlm force 需要配置多模态兜底（{vlm_config.setup_hint}）",
              file=sys.stderr)
        return 2

    response = None
    session_id = args.session or ""
    type_value = args.type_value or "0"
    round_no = "1"
    if args.response:
        response = json.loads(Path(args.response).read_text(encoding="utf-8"))
        session_id = parse_challenge(response).session_id or session_id
    elif not session_id:
        identity = BusinessIdentity.from_device(dev, sk)
        print(f"[1/3] sendCaptcha phone={args.phone} ...", file=sys.stderr, flush=True)
        result, status, _headers = send_captcha(args.phone, identity, args.cc)
        session_id = extract_sid_485(result)
        if not session_id:
            print(json.dumps(result, ensure_ascii=False)[:1000], file=sys.stderr)
            print(f"[!] 未拿到 485 sessionId，HTTP={status}", file=sys.stderr)
            return 2
        type_value = args.type_value or extract_type_485(result) or type_value
        print(f"      sessionId={session_id}", file=sys.stderr, flush=True)
        time.sleep(0.6)

    attempts = max(1, args.attempts)
    last = None
    for attempt in range(1, attempts + 1):
        if response is None or attempt > 1:
            print(f"[{min(attempt + 1, 3)}/3] app_call attempt={attempt}", file=sys.stderr, flush=True)
            response, info = app_call(session_id, sk, dev, no=round_no,
                                      type_value=type_value,
                                      user_id=str(dev.get("userid", "")),
                                      ua=cli_ua, transport=args.transport)
            if response.get("code") != 1:
                print(json.dumps(response, ensure_ascii=False)[:1000], file=sys.stderr)
                return 3
        challenge = parse_challenge(response)
        type_value = str(challenge.type)
        round_no = challenge.no or round_no
        print(f"      题型={challenge.type} {challenge.type_name} no={challenge.no}",
              file=sys.stderr, flush=True)
        try:
            result = solve_challenge(
                challenge, sk=sk, device=dev, submit=not args.no_submit,
                user_id=str(dev.get("userid", "")), manual_rel=args.rel,
                target_index=args.target_index, workdir=Path(args.workdir) / time.strftime("%Y%m%d_%H%M%S"),
                headless=not args.headful, transport=args.transport,
                synth=not args.native_drag,
                drag_steps=args.drag_steps,
                synth_interval_ms=args.synth_interval_ms,
                click_order=_int_list(args.click_order),
                prompt_words=_word_list(args.prompt_words),
                one_stage=args.one_stage,
                d_source=args.d_source,
                vlm_mode=args.vlm,
                vlm_config=vlm_config,
                ua=cli_ua,
            )
        except (CaptchaError, RiskControlError) as exc:
            print(f"[!] {exc}", file=sys.stderr)
            return 4
        last = result
        if args.no_submit or verify_succeeded(result.response or {}):
            payload = result.public(full_d=args.full_d)
            if args.out:
                _write(args.out, payload)
            if args.json:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print(f"验证通过: type={result.type} {result.type_name} "
                      f"d={result.d_len} sld_points={result.sld_points}")
            return 0
        print("[!] app_verify 未通过:", json.dumps(result.response, ensure_ascii=False)[:500],
              file=sys.stderr)
        new_resp = (result.response or {}).get("data") if isinstance(result.response, dict) else None
        if isinstance(new_resp, str):
            try:
                new_resp = json.loads(new_resp)
            except Exception:
                new_resp = None
        if isinstance(new_resp, dict) and (new_resp.get("bgImage") or new_resp.get("bgList")):
            response = {"code": 1, "msg": "sucess", "data": new_resp}
            type_value = str(new_resp.get("type") or type_value)
            round_no = str(new_resp.get("no") or round_no)
        else:
            response = None
    if last is not None:
        payload = last.public(full_d=args.full_d)
        if args.out:
            _write(args.out, payload)
        print(json.dumps(payload, ensure_ascii=False)[:2000] if args.json else "验证失败",
              file=sys.stdout)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

