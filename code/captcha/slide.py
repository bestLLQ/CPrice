
from __future__ import annotations

import math
import io
import random
from typing import Any

import numpy as np
from PIL import Image

from .constants import SLIDE_IMG_W


def _load_pair(bg: Any, piece: Any):
    if isinstance(bg, Image.Image):
        bg_img = bg
    elif isinstance(bg, (bytes, bytearray)):
        bg_img = Image.open(io.BytesIO(bg))
    else:
        bg_img = Image.open(bg)
    if isinstance(piece, Image.Image):
        pc_img = piece
    elif isinstance(piece, (bytes, bytearray)):
        pc_img = Image.open(io.BytesIO(piece))
    else:
        pc_img = Image.open(piece)
    bg_arr = np.asarray(bg_img.convert("RGB"), dtype=np.float64)
    pc = np.asarray(pc_img.convert("RGBA"), dtype=np.float64)
    alpha = pc[..., 3]
    mask = alpha >= 200
    if mask.sum() < 50:
        mask = alpha > 10
    return bg_arr, pc[..., :3], mask


def _residual_at(bg, template, mask, y, x):
    patch = bg[y:y + template.shape[0], x:x + template.shape[1]]
    inv = 255.0 - template
    num = ((patch - template) * inv).sum(2)[mask].sum()
    den = (inv * inv).sum(2)[mask].sum()
    w = float(np.clip(num / max(den, 1e-9), 0.0, 1.0))
    residual = (((patch - (w * 255.0 + (1.0 - w) * template)) ** 2).sum(2)[mask]).mean()
    return float(residual), w


def find_gap(bg: Any, piece: Any, y_search: int = 2, subpixel: bool = True):
    bg_arr, pc, mask = _load_pair(bg, piece)
    ys, xs = np.nonzero(mask)
    if not len(xs):
        raise ValueError("滑块 piece 没有有效 alpha 区域")
    y0, y1, x0, x1 = int(ys.min()), int(ys.max()), int(xs.min()), int(xs.max())
    template = pc[y0:y1 + 1, x0:x1 + 1]
    alpha = mask[y0:y1 + 1, x0:x1 + 1]
    th, tw = alpha.shape
    if bg_arr.shape[0] == pc.shape[0]:
        y_lo = y_hi = y0
    else:
        y_lo, y_hi = 0, bg_arr.shape[0] - th
    best = None
    for y in range(max(0, y_lo), min(y_hi, bg_arr.shape[0] - th) + 1):
        curve = np.empty(max(1, bg_arr.shape[1] - tw + 1))
        for x in range(curve.size):
            curve[x], _ = _residual_at(bg_arr, template, alpha, y, x)
        i = int(np.argmin(curve))
        if best is None or curve[i] < best[0]:
            best = (curve[i], y, i, curve)
    peak, _y, x, curve = best
    conf = float(np.median(curve) / max(peak, 1e-9))
    if subpixel and 0 < x < curve.size - 1:
        a, b, c = curve[x - 1], curve[x], curve[x + 1]
        den = a - 2 * b + c
        if abs(den) > 1e-9:
            x += float(np.clip(0.5 * (a - c) / den, -1, 1))
    return float(x), conf, curve


def piece_alpha_offset(piece: Any) -> float:
    if isinstance(piece, Image.Image):
        pc = np.asarray(piece.convert("RGBA"), dtype=np.uint8)
    elif isinstance(piece, (bytes, bytearray)):
        pc = np.asarray(Image.open(io.BytesIO(piece)).convert("RGBA"), dtype=np.uint8)
    else:
        pc = np.asarray(Image.open(piece).convert("RGBA"), dtype=np.uint8)
    alpha = pc[..., 3]
    mask = alpha >= 200
    if mask.sum() < 50:
        mask = alpha > 10
    xs = np.nonzero(mask)[1]
    return float(xs.min()) if xs.size else 0.0


def scale_for(screen_width: float, image_width: float = SLIDE_IMG_W) -> float:
    return float(screen_width) / float(image_width)


def human_track(distance_px: float, scale: float = 1.0, rng=None):
    rng = rng or random
    dist = float(distance_px) * scale
    n = rng.randint(28, 42)
    duration = rng.uniform(620, 1150)
    overshoot = dist + rng.uniform(2, 6) * scale / 3.0
    out = []
    t = 0.0
    for k in range(n + 1):
        p = k / n
        ease = 1 - (1 - p) ** 3
        if p > 0.85:
            ease = min(1.0, ease + (p - 0.85) * 0.3)
        x = overshoot * ease
        if p > 0.93:
            x = dist + (overshoot - dist) * (1 - (p - 0.93) / 0.07)
        t += duration / n * rng.uniform(0.6, 1.5)
        out.append((int(t), round(x, 2), round(rng.uniform(-1.2, 1.2), 2)))
    out[-1] = (int(duration * rng.uniform(1.0, 1.05)), round(dist, 2), 0.0)
    return out

