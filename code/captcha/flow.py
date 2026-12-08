
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .api import app_verify
from .constants import (CAPTCHA_SDK_VERSION, DEFAULT_PHONE, SUPPORTED_TYPES,
                        app_ua_for_device, webview_ua_for_device)
from .errors import CaptchaError, ImageRecognitionError, UnsupportedCaptchaType
from .images import choose_candidate, decode_data_url, rank_candidates, save_image
from .models import Challenge, as_type, parse_challenge
from .offline_d import (build_env_data, build_from_page as build_offline_d,
                        trace_from_xys)
from .page import CaptchaPage, PageClickResult, PageDragResult
from .rotate import distance_for_angle, estimate_angle
from .slide import find_gap, piece_alpha_offset
from .track import (build_click_verify_plaintext, build_verify_plaintext,
                    DEFAULT_DGYRO_OFFSET_MS, compact_xys, gen_dgyro, sld_from_track,
                    sld_from_segments, sld_from_xys, xys_from_sld_segment)
from .type3 import recognize_type3
from .vlm import VlmConfig


def _redact_secrets(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: ("<redacted>" if str(key).lower() == "sk" else _redact_secrets(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_secrets(item) for item in value]
    return value


@dataclass(slots=True)
class SolveResult:
    type: int
    type_name: str
    solution: dict
    d_len: int
    sld_points: int
    response: dict | None = None
    plaintext: dict | None = None
    page: dict = field(default_factory=dict)

    def public(self, *, full_d: bool = False) -> dict:
        out = _redact_secrets(asdict(self))
        if out.get("plaintext"):
            pt = dict(out["plaintext"])
            if pt.get("d") and not full_d:
                pt["d"] = f"<{len(pt['d'])} chars>"
            out["plaintext"] = pt
        return out


def _dsf_for_device(device: dict) -> float:
    dss = str(device.get("dss") or "")
    try:
        return float(dss.rsplit(",", 1)[1])
    except Exception:
        value = device.get("dsf")
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
        raise ValueError("设备缺少 dss/dsf：无法确定屏幕密度，不允许回退 KB2000 的 3.0")


def _viewport_for_device(device: dict) -> tuple[int, int]:
    dss = str(device.get("dss") or "")
    try:
        w, h, dsf = [float(x) for x in dss.split(",")[:3]]
        if w <= 0 or h <= 0 or dsf <= 0:
            raise ValueError(dss)
        return int(round(w / dsf)), int(round(h / dsf))
    except Exception:
        raise ValueError(
            "设备缺少有效 dss(w,h,density)：无法确定 viewport，"
            "不允许回退 KB2000 的 360x800")


def _save_challenge(challenge: Challenge, workdir: str | Path | None) -> dict:
    if not workdir:
        return {}
    root = Path(workdir)
    root.mkdir(parents=True, exist_ok=True)
    saved = {}
    if challenge.bg_image:
        saved["bg"] = str(save_image(challenge.bg_image, root / "bg.webp"))
    if challenge.piece_image:
        saved["piece"] = str(save_image(challenge.piece_image, root / "piece.webp"))
    if challenge.prompt_image:
        saved["prompt"] = str(save_image(challenge.prompt_image, root / "prompt.webp"))
    for i, item in enumerate(challenge.candidates):
        saved[f"candidate_{i}"] = str(save_image(item, root / f"candidate_{i}.webp"))
    (root / "challenge.json").write_text(
        json.dumps(_redact_secrets(challenge.raw), ensure_ascii=False, indent=2),
        encoding="utf-8")
    return saved


def dgyro_offset_from_extra(extra: dict | None) -> int:
    value = (extra or {}).get("dgyro_offset_ms")
    return int(DEFAULT_DGYRO_OFFSET_MS if value is None else value)


def finalize_plaintext(pt: dict, captcha_type: int) -> dict:
    return dict(pt)


def _run_page(challenge: Challenge, *, manual_rel: float | None,
              target_index: int | None, viewport: tuple[int, int], dsf: float,
              headless: bool, synth: bool, drag_steps: int | None = None,
              synth_interval_ms: int | None = None,
              click_order: list[int] | None = None,
              prompt_words: list[str] | None = None, webview_ua: str = "",
              one_stage: bool = False,
              vlm_mode: str = "auto",
              vlm_config: VlmConfig | None = None,
              device_info: dict | None = None,
              ) -> tuple[PageDragResult | PageClickResult, dict]:
    page_kwargs = {}
    browser_kwargs = {"ua": webview_ua} if webview_ua else {}
    # 浏览器内 navigator/WebGL/屏幕指纹按当前设备画像独立生成。
    browser_kwargs["device_info"] = dict(device_info or {})
    if drag_steps is not None:
        page_kwargs["steps"] = max(3, int(drag_steps))
    if synth_interval_ms is not None:
        page_kwargs["synth_interval_ms"] = max(1, int(synth_interval_ms))
    if challenge.type in (0, 1):
        if not challenge.bg_image or not challenge.piece_image:
            raise CaptchaError("滑块题缺少 bgImage/image")
        bg_bytes = decode_data_url(challenge.bg_image)
        piece_bytes = decode_data_url(challenge.piece_image)
        gap, conf, _curve = find_gap(bg_bytes, piece_bytes)
        alpha_x = piece_alpha_offset(piece_bytes)
        slide_kwargs = dict(page_kwargs)
        slide_kwargs["two_stage"] = not one_stage
        with CaptchaPage(headless=headless, viewport=viewport, dsf=dsf,
                         **browser_kwargs) as page:
            page.open_challenge(challenge.raw, challenge.type)
            drag = page.drag_slide(gap, synth=synth, piece_alpha_x=alpha_x,
                                   **slide_kwargs)
        return drag, {"gap_x": round(gap, 2), "piece_alpha_x": round(alpha_x, 2),
                      "confidence": round(conf, 2)}

    if challenge.type == 2:
        if not challenge.bg_image or not challenge.piece_image:
            raise CaptchaError("旋转题缺少 bgImage/image")
        if manual_rel is not None:
            rel, peak = float(manual_rel), None
        else:
            rel, peak = estimate_angle(
                decode_data_url(challenge.bg_image),
                decode_data_url(challenge.piece_image))
        dist_css = distance_for_angle(rel, viewport[0])
        rotate_kwargs = dict(page_kwargs)
        rotate_kwargs.setdefault("steps", 36)
        rotate_kwargs.setdefault("synth_interval_ms", 6)
        with CaptchaPage(headless=headless, viewport=viewport, dsf=dsf,
                         **browser_kwargs) as page:
            page.open_challenge(challenge.raw, challenge.type)
            drag = page.drag_rotate(dist_css, synth=synth, **rotate_kwargs)
        solution = {"rel_deg": round(rel, 2), "page_x": round(rel / 2.0, 2),
                    "dist_css": round(dist_css, 2)}
        if peak is not None:
            solution["peak"] = round(float(peak), 2)
        return drag, solution

    if challenge.type == 3:
        if not challenge.prompt_image or not challenge.bg_image:
            raise CaptchaError("顺序点选题缺少提示图或 bgImage")
        try:
            match = recognize_type3(
                challenge.prompt_image, challenge.bg_image,
                words=prompt_words, click_order=click_order,
            )
        except ImageRecognitionError:
            # 本地 OCR/分类失败或不确定时，用多模态（DeepSeek）兜底，
            # 与 type5 的 choose_candidate 行为一致。
            mode = (vlm_mode or "auto").lower()
            if click_order is not None or mode == "off":
                raise
            from .vlm import solve_type3_vlm
            cfg = vlm_config if vlm_config is not None else VlmConfig.from_env()
            if not cfg.configured:
                raise
            words, order, confidence, reason = solve_type3_vlm(
                challenge.prompt_image, challenge.bg_image, config=cfg)
            match = recognize_type3(
                challenge.prompt_image, challenge.bg_image,
                words=words, click_order=order,
            )
            match.confident = confidence >= 0.45
            match.scores = [confidence] * len(order)
        with CaptchaPage(headless=headless, viewport=viewport, dsf=dsf,
                         **browser_kwargs) as page:
            page.open_challenge(challenge.raw, challenge.type)
            click = page.click_type3(match.order)
        return click, {
            "prompt_words": match.words,
            "click_order": match.order,
            "match_scores": [round(v, 6) for v in match.scores],
            "confident": match.confident,
            "cell_labels": match.cell_labels,
        }

    if challenge.type == 5:
        if not challenge.prompt_image or not challenge.candidates:
            raise CaptchaError("识别拖动题缺少 prompt image 或 bgList")
        match = choose_candidate(
            challenge.prompt_image, challenge.candidates, target_index,
            vlm_mode=vlm_mode, vlm_config=vlm_config)
        with CaptchaPage(headless=headless, viewport=viewport, dsf=dsf,
                         **browser_kwargs) as page:
            page.open_challenge(challenge.raw, challenge.type)
            drag = page.drag_type5(match.index, synth=synth, **page_kwargs)
        solution = {
            "target_index": match.index,
            "match_score": match.score,
            "candidate_scores": match.scores,
            "confident": match.confident,
            "recognizer": match.source,
            "reason": match.reason,
        }
        if match.model:
            solution["vlm_model"] = match.model
        if match.provider:
            solution["vlm_provider"] = match.provider
        return drag, solution

    raise UnsupportedCaptchaType(f"暂不支持题型 {challenge.type}（{challenge.type_name}）")


def solve_challenge(challenge: Challenge | dict | str, *, sk: str,
                    device: dict | None = None, submit: bool = True,
                    user_id: str = "", manual_rel: float | None = None,
                    target_index: int | None = None,
                    viewport: tuple[int, int] | None = None,
                    dsf: float | None = None, headless: bool = True,
                    transport: str = "curl", workdir: str | Path | None = None,
                    synth: bool = True, drag_steps: int | None = None,
                    synth_interval_ms: int | None = None,
                    click_order: list[int] | None = None,
                    prompt_words: list[str] | None = None,
                    one_stage: bool = False,
                    d_source: str = "auto",
                    vlm_mode: str = "auto",
                    vlm_config: VlmConfig | None = None,
                    ua: str = "") -> SolveResult:
    if not isinstance(challenge, Challenge):
        challenge = parse_challenge(challenge)
    if challenge.type not in SUPPORTED_TYPES:
        raise UnsupportedCaptchaType(f"暂不支持题型 {challenge.type}（{challenge.type_name}）")

    dev = dict(device or {})
    viewport = viewport or _viewport_for_device(dev)
    dsf = float(dsf or _dsf_for_device(dev))
    saved = _save_challenge(challenge, workdir)
    action, solution = _run_page(
        challenge, manual_rel=manual_rel, target_index=target_index,
        viewport=viewport, dsf=dsf, headless=headless, synth=synth,
        drag_steps=drag_steps, synth_interval_ms=synth_interval_ms,
        click_order=click_order, prompt_words=prompt_words,
        webview_ua=webview_ua_for_device(dev),
        one_stage=one_stage,
        vlm_mode=vlm_mode,
        vlm_config=vlm_config,
        device_info=dev,
    )

    # app_verify 必须与 app_call 用同一个 UA（同会话同一台设备），
    # 调用方传入的 ua 优先；不能回退成写死 KB2000 的默认 Dalvik UA。
    ua = (str(ua or "").strip() or os.environ.get("DEWU_APP_UA")
          or app_ua_for_device(dev))
    if isinstance(action, PageClickResult):
        pt = build_click_verify_plaintext(
            challenge.session_id, sk, action.d, action.payload or {},
            user_id=user_id, device=dev,
            bcv=str(dev.get("bcv") or CAPTCHA_SDK_VERSION),
        )
        response = None
        if submit:
            response, _info = app_verify(pt, sk, ua=ua, transport=transport)
        page_info = {
            "start": [round(action.start_x, 3), round(action.start_y, 3)],
            "end": [round(action.end_x, 3), round(action.end_y, 3)],
            "distance_css": 0,
            "dsf": action.dsf,
            "xys": (action.payload or {}).get("xys"),
            "payload_keys": sorted((action.payload or {}).keys()),
            "saved": saved,
            "cell_indices": action.cell_indices,
            "click_points": action.click_points,
            "token": (action.payload or {}).get("token"),
            "pts": (action.payload or {}).get("pts"),
            "x": (action.payload or {}).get("x"),
            "width": (action.payload or {}).get("width"),
        }
        page_info.update(action.extra)
        return SolveResult(
            type=challenge.type,
            type_name=challenge.type_name,
            solution=solution,
            d_len=len(action.d),
            sld_points=0,
            response=response,
            plaintext=pt,
            page=page_info,
        )

    drag = action

    segments = (drag.extra or {}).get("sld_segments")
    if segments:
        segment_starts = (drag.extra or {}).get("sld_segment_starts")
        sld, t0 = sld_from_segments(
            segments, drag.start_x, drag.start_y, dsf=drag.dsf,
            counts=(drag.extra or {}).get("sld_counts"),
            pause_ms=int((drag.extra or {}).get("sld_pause_ms") or 236),
            starts=(segment_starts
                    if segment_starts is not None else None),
        )
    elif drag.xys:
        xys_kwargs = {}
        if challenge.type in (0, 1):

            xys_kwargs = dict(k_after=0, k_dt_ms=41, move_s=0.043137256)
        elif challenge.type == 2:

            xys_kwargs = dict(k_after=0, k_dt_ms=111,
                              move_s=0.019607844, end_event_dt=74)
        sld, t0 = sld_from_xys(
            drag.xys, drag.start_x, drag.start_y, dsf=drag.dsf,
            n=(drag.extra or {}).get("sld_move_count"), **xys_kwargs
        )
    else:
        point_count = 117 if challenge.type in (0, 1, 2) else 44
        sld, t0 = sld_from_track(drag.track, drag.start_x, drag.start_y,
                                 dsf=drag.dsf, n=point_count)


    dgyro_offset = dgyro_offset_from_extra(drag.extra)
    dgyro = gen_dgyro(t0=t0 + dgyro_offset,
                      n=44 if challenge.type == 2 else 30)
    page_d = drag.d
    d, used_d_source, d_fallback = page_d, "page", ""
    offline_payload = drag.payload or {}
    offline_x = None
    offline_xys = None
    if segments and len(segments) >= 2:



        offline_xys, final_disp = xys_from_sld_segment(
            sld, segment_index=1, dsf=drag.dsf)
        offline_x = int(final_disp)
        offline_payload = dict(offline_payload)
        offline_payload["x"] = offline_x
        offline_payload["xys"] = offline_xys
        offline_payload["trace"] = trace_from_xys(offline_xys)



    if challenge.type in (0, 1) and offline_payload.get("xys"):
        offline_payload = dict(offline_payload)
        offline_xys = compact_xys(offline_payload["xys"], 17)
        offline_payload["xys"] = offline_xys
        offline_payload["trace"] = trace_from_xys(offline_xys)



    use_offline = d_source == "offline" or (
        d_source == "auto" and challenge.type in (0, 1, 2))
    if use_offline:
        try:
            offline_env = offline_payload.get("data")
            if not offline_env:
                # 页面没吐 env 时按当前设备生成，而不是回退写死的
                # KB2000 360x800/dpr3（会与 dss/viewport 自相矛盾）。
                offline_env = build_env_data(
                    ua=webview_ua_for_device(dev),
                    width=viewport[0], height=viewport[1], dpr=dsf)
            d = build_offline_d(
                offline_payload, session_id=challenge.session_id,
                type_=challenge.type, data=offline_env,
            )
            used_d_source = "offline"
        except Exception as exc:
            d_fallback = f"{type(exc).__name__}: {exc}"
            used_d_source = "page"
    pt = build_verify_plaintext(
        challenge.session_id, sk, sld, dgyro, d, user_id=user_id,
        device=dev, t0=t0, bcv=str(dev.get("bcv") or CAPTCHA_SDK_VERSION),
        dist_px=drag.dist * drag.dsf, payload=drag.payload,
    )
    pt = finalize_plaintext(pt, challenge.type)
    response = None
    if submit:
        response, _info = app_verify(pt, sk, ua=ua, transport=transport)
    page_info = {
        "start": [round(drag.start_x, 3), round(drag.start_y, 3)],
        "end": [round(drag.end_x, 3), round(drag.end_y, 3)],
        "distance_css": round(drag.dist, 3),
        "dsf": drag.dsf,
        "xys": drag.xys,
        "payload_keys": sorted((drag.payload or {}).keys()),
        "saved": saved,
        "dgyro_offset_ms": dgyro_offset,
        "d_source": used_d_source,
        "d_page_len": len(page_d),
        "d_x": offline_x if offline_x is not None else (drag.payload or {}).get("x"),
        "d_xys_points": (len(offline_xys.split("|")) if offline_xys else
                         len(str(drag.xys or "").split("|"))),
    }
    if d_fallback:
        page_info["d_fallback"] = d_fallback
    if drag.payload and drag.payload.get("pc"):
        page_info["pc"] = drag.payload.get("pc")
        page_info["pn"] = drag.payload.get("pn")
    if drag.payload:
        for key in ("x", "width", "type", "pts", "trace"):
            if drag.payload.get(key) is not None:
                page_info[key] = drag.payload.get(key)
        env = drag.payload.get("data")
        if isinstance(env, str):
            try:
                env = json.loads(env)
            except Exception:
                pass
        if env:
            page_info["vm_env"] = env
    if challenge.type == 5:
        page_info["target_index"] = drag.candidate_index
        page_info["candidate_source_indices"] = challenge.candidate_source_indices
        page_info["blank_index"] = challenge.blank_index
        if drag.candidate_index is not None:
            try:
                page_info["bg_index"] = challenge.candidate_source_indices[drag.candidate_index]
            except IndexError:
                pass
    if drag.extra:
        page_info.update(drag.extra)
    return SolveResult(
        type=challenge.type,
        type_name=challenge.type_name,
        solution=solution,
        d_len=len(d),
        sld_points=len(sld.split("|")),
        response=response,
        plaintext=pt,
        page=page_info,
    )


def solve_response(resp: dict | str, **kwargs) -> SolveResult:
    return solve_challenge(parse_challenge(resp), **kwargs)

