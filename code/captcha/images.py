
from __future__ import annotations

import base64
import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

import numpy as np
from PIL import Image

from .errors import ImageRecognitionError

try:
    import cv2
except Exception:
    cv2 = None


def decode_data_url(value: Any) -> bytes:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if not isinstance(value, str):
        raise TypeError(f"不支持的图片字段: {type(value).__name__}")
    text = re.sub(r"\s+", "", value)
    if text.startswith("data:"):
        text = text.split(",", 1)[1]
    text = text.replace("-", "+").replace("_", "/")
    raw = base64.b64decode(text + "=" * (-len(text) % 4))
    for sig in (b"RIFF", b"\x89PNG", b"\xff\xd8\xff"):
        pos = raw.find(sig)
        if pos >= 0:
            return raw[pos:]
    return raw


def open_image(value: Any) -> Image.Image:
    if isinstance(value, Image.Image):
        return value.copy()
    if isinstance(value, (str, Path)):
        text = str(value)


        if not text.startswith(("data:", "http://", "https://")) and len(text) < 4096:
            try:
                path = Path(text)
                if path.exists():
                    return Image.open(path)
            except OSError:
                pass
    return Image.open(io.BytesIO(decode_data_url(value)))


def save_image(value: Any, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(decode_data_url(value))
    return path


def _rgb_array(image: Image.Image) -> np.ndarray:
    return np.asarray(image.convert("RGB"), dtype=np.uint8)


def _rgba_arrays(image: Image.Image) -> tuple[np.ndarray, np.ndarray]:
    arr = np.asarray(image.convert("RGBA"), dtype=np.uint8)
    alpha = arr[..., 3]
    mask = alpha > 16
    if mask.sum() < 32:
        mask = np.ones(alpha.shape, dtype=bool)
    return arr[..., :3], mask


def _hist_score(a: np.ndarray, b: np.ndarray) -> float:
    def hist(x):
        arr = _rgb_array(Image.fromarray(x)).reshape(-1, 3)
        h, _ = np.histogramdd(arr, bins=(8, 8, 8), range=((0, 256),) * 3)
        h = h / max(h.sum(), 1.0)
        return h

    ha, hb = hist(a), hist(b)
    return float(np.minimum(ha, hb).sum())


def _numpy_template_score(prompt: np.ndarray, mask: np.ndarray,
                          candidate: np.ndarray) -> float:
    best = 0.0
    ch, cw = candidate.shape[:2]
    for scale in np.linspace(0.22, 1.0, 14):
        th, tw = int(prompt.shape[0] * scale), int(prompt.shape[1] * scale)
        if th < 8 or tw < 8 or th > ch or tw > cw:
            continue
        tpl = cv2.resize(prompt, (tw, th), interpolation=cv2.INTER_AREA) if cv2 else np.asarray(
            Image.fromarray(prompt).resize((tw, th), Image.Resampling.BILINEAR))
        msk = cv2.resize(mask.astype(np.uint8), (tw, th), interpolation=cv2.INTER_NEAREST) if cv2 else np.asarray(
            Image.fromarray(mask.astype(np.uint8) * 255).resize((tw, th), Image.Resampling.NEAREST)) > 0
        if msk.sum() < 16:
            continue
        tpl_gray = _rgb_array(Image.fromarray(tpl)).mean(2)
        cand_gray = candidate.mean(2)
        if cv2 is not None:
            try:
                res = cv2.matchTemplate(cand_gray.astype(np.float32), tpl_gray.astype(np.float32),
                                        cv2.TM_CCOEFF_NORMED, mask=msk.astype(np.float32))
                best = max(best, float(np.nanmax(res)))
                continue
            except Exception:
                pass

        for y in range(0, ch - th + 1, 2):
            for x in range(0, cw - tw + 1, 2):
                p = cand_gray[y:y + th, x:x + tw][msk]
                q = tpl_gray[msk]
                p = p - p.mean()
                q = q - q.mean()
                den = float(np.linalg.norm(p) * np.linalg.norm(q))
                if den > 1e-6:
                    best = max(best, float((p * q).sum() / den))
    return max(0.0, min(1.0, best))


def _feature_score(prompt: np.ndarray, mask: np.ndarray, candidate: np.ndarray) -> float:
    if cv2 is None:
        return 0.0
    p_gray = _rgb_array(Image.fromarray(prompt)).mean(2).astype(np.uint8)
    c_gray = candidate.mean(2).astype(np.uint8)
    m = mask.astype(np.uint8) * 255
    methods = []
    for name in ("SIFT", "ORB"):
        try:
            detector = getattr(cv2, name).create()
            kp1, d1 = detector.detectAndCompute(p_gray, m)
            kp2, d2 = detector.detectAndCompute(c_gray, None)
            if d1 is None or d2 is None or len(kp1) < 4 or len(kp2) < 4:
                methods.append(0.0)
                continue
            norm = cv2.NORM_L2 if name == "SIFT" else cv2.NORM_HAMMING
            matches = cv2.BFMatcher(norm).knnMatch(d1, d2, k=2)
            good = [a for a, b in matches if a.distance < 0.75 * b.distance]
            if not good:
                methods.append(0.0)
                continue
            if len(good) >= 4:
                src = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
                dst = np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
                _h, inliers = cv2.findHomography(src, dst, cv2.RANSAC, 4.0)
                inlier_ratio = float(inliers.mean()) if inliers is not None else 0.0
            else:
                inlier_ratio = 0.0
            methods.append(min(1.0, len(good) / 20.0) * (0.55 + 0.45 * inlier_ratio))
        except Exception:
            methods.append(0.0)
    return max(methods) if methods else 0.0


@dataclass(slots=True)
class CandidateMatch:
    index: int
    score: float
    scores: list[float]
    confident: bool
    source: str = "cv"
    reason: str = ""
    model: str = ""
    provider: str = ""


def rank_candidates(prompt: Any, candidates: Iterable[Any]) -> CandidateMatch:
    prompt_img = open_image(prompt)
    p_rgb, p_mask = _rgba_arrays(prompt_img)
    cands = [open_image(c) for c in candidates]
    if not cands:
        raise ImageRecognitionError("识别拖动题没有候选图片")

    scores: list[float] = []
    for cand in cands:
        c_rgb = _rgb_array(cand)
        feat = _feature_score(p_rgb, p_mask, c_rgb)
        tpl = _numpy_template_score(p_rgb, p_mask, c_rgb)
        hist = _hist_score(p_rgb[p_mask], c_rgb)
        scores.append(round(0.55 * feat + 0.35 * tpl + 0.10 * hist, 6))

    order = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)
    best = order[0]
    second = scores[order[1]] if len(order) > 1 else 0.0
    margin = scores[best] - second
    confident = scores[best] >= 0.28 and margin >= 0.025
    return CandidateMatch(best, scores[best], scores, confident, source="cv")


def choose_candidate(prompt: Any, candidates: Iterable[Any], index: int | None = None,
                     *, vlm_mode: str = "auto", vlm_config: Any = None
                     ) -> CandidateMatch:
    match = rank_candidates(prompt, candidates)
    if index is not None:
        if not 0 <= index < len(match.scores):
            raise ImageRecognitionError(f"候选序号越界: {index}")
        return CandidateMatch(index, match.scores[index], match.scores, True,
                              source="manual")

    mode = (vlm_mode or "auto").lower()
    if mode not in ("auto", "off", "force"):
        raise ImageRecognitionError(f"未知多模态模式: {vlm_mode}")
    if mode == "auto" and match.confident:
        return match
    if mode == "off":
        if match.confident:
            return match
        raise ImageRecognitionError(
            f"识别不确定，候选分数={match.scores}；多模态兜底已关闭，"
            "可用 --target-index 手动指定")


    from .errors import VlmError
    from .vlm import VlmConfig, choose_candidate_vlm

    cfg = vlm_config if vlm_config is not None else VlmConfig.from_env()
    if not cfg.configured:
        if mode == "force":
            raise ImageRecognitionError(
                f"--vlm force 需要配置多模态兜底（{cfg.setup_hint}）")
        raise ImageRecognitionError(
            f"识别不确定，候选分数={match.scores}；未配置多模态兜底"
            f"（{cfg.setup_hint}），可用 --target-index 手动指定")
    try:
        chosen = choose_candidate_vlm(prompt, candidates, config=cfg)
    except VlmError as exc:
        if mode == "force":
            raise ImageRecognitionError(f"多模态兜底失败: {exc}") from exc
        raise ImageRecognitionError(
            f"识别不确定，候选分数={match.scores}；多模态兜底也失败: {exc}"
            "；可用 --target-index 手动指定") from exc
    return CandidateMatch(
        index=chosen.index,
        score=chosen.score,
        scores=match.scores,
        confident=chosen.confident,
        source="vlm",
        reason=chosen.reason,
        model=chosen.model,
        provider=chosen.provider,
    )

