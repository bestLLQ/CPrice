
from __future__ import annotations

import math
from typing import Any

import numpy as np
from PIL import Image

from .images import open_image

NANG = 1440
RING = (100.5, 107.0)
PIECE = (89.0, 96.0)
BAND_SAMPLES = 8




RING_BANDS = (
    (100.5, 107.0), (101.0, 106.0), (102.0, 108.0), (101.5, 107.5),
    (100.0, 106.0), (102.0, 110.0), (103.0, 109.0), (99.0, 105.0),
    (101.0, 104.0), (102.0, 104.0), (103.0, 107.0), (100.0, 108.0),
)
PIECE_BANDS = (
    (89.0, 96.0), (90.0, 97.0), (92.0, 97.0), (88.0, 98.0),
    (89.0, 98.0), (91.0, 98.0), (87.0, 96.0), (94.0, 97.0),
    (92.0, 96.0), (88.0, 96.0), (90.0, 95.0),
)


def _arr(value: Any) -> np.ndarray:
    return np.asarray(open_image(value).convert("RGBA"), dtype=np.float64)


def _band(img: np.ndarray, r0: float, r1: float,
          n: int = BAND_SAMPLES) -> np.ndarray:
    h, w = img.shape[:2]
    ang = np.linspace(0, 2 * math.pi, NANG, endpoint=False)
    acc = np.zeros((NANG, img.shape[2]))
    for r in np.linspace(r0, r1, n):
        x = np.clip((w - 1) / 2.0 + r * np.cos(ang), 0, w - 1.001)
        y = np.clip((h - 1) / 2.0 + r * np.sin(ang), 0, h - 1.001)
        x0, y0 = x.astype(int), y.astype(int)
        fx, fy = x - x0, y - y0
        for c in range(img.shape[2]):
            acc[:, c] += (
                (img[y0, x0, c] * (1 - fx) + img[y0, x0 + 1, c] * fx) * (1 - fy)
                + (img[y0 + 1, x0, c] * (1 - fx) + img[y0 + 1, x0 + 1, c] * fx) * fy
            )
    return acc / n


def _chroma(v: np.ndarray) -> np.ndarray:
    return np.stack([v[:, 0] - v[:, 1], v[:, 1] - v[:, 2],
                     v[:, 2] - v[:, 0]], 1)


def _feature(img: np.ndarray, bands: tuple[float, float]) -> np.ndarray:
    v = _chroma(_band(img, bands[0], bands[1]))
    return (v - v.mean(0)) / (v.std(0) + 1e-9)


def _rotate_piece(piece: Image.Image, rel_deg: float) -> Image.Image:
    center = ((piece.width - 1) / 2.0, (piece.height - 1) / 2.0)

    return piece.rotate(-float(rel_deg), resample=Image.BICUBIC, center=center)


def _peak_angle(a: np.ndarray, b: np.ndarray) -> tuple[float, float]:
    corr = np.fft.ifft(
        np.fft.fft(a, axis=0) * np.conj(np.fft.fft(b, axis=0)), axis=0
    ).real.sum(1)
    k = int(np.argmax(corr))
    y0, y1, y2 = corr[(k - 1) % NANG], corr[k], corr[(k + 1) % NANG]
    delta = 0.5 * (y0 - y2) / (y0 - 2 * y1 + y2 + 1e-12)
    return ((k + delta) * 360.0 / NANG) % 360.0, float(corr[k])


def _circular_median(values: list[float]) -> float:
    radians = np.deg2rad(np.asarray(values, dtype=np.float64))

    center = math.atan2(float(np.mean(np.sin(radians))),
                        float(np.mean(np.cos(radians))))
    unwrapped = (radians - center + math.pi) % (2 * math.pi) - math.pi + center
    return math.degrees(float(np.median(unwrapped))) % 360.0


def estimate_angle(bg: Any, piece: Any, bands=None) -> tuple[float, float]:
    bg_arr = _arr(bg)
    piece_img = open_image(piece).convert("RGBA")
    piece_arr = np.asarray(piece_img, np.float64)

    if bands is not None:
        ring_bands, piece_bands = (bands[0],), (bands[1],)
    else:
        ring_bands, piece_bands = RING_BANDS, PIECE_BANDS

    ring_features = {rb: _feature(bg_arr, rb) for rb in ring_bands}
    piece_features = {pb: _feature(piece_arr, pb) for pb in piece_bands}
    angles: list[float] = []
    peaks: list[float] = []
    for rb in ring_bands:
        for pb in piece_bands:
            angle, peak = _peak_angle(ring_features[rb], piece_features[pb])
            angles.append(angle)
            peaks.append(peak)

    rough = _circular_median(angles)
    rel = int(round(rough / 2.0)) * 2
    return float(rel % 360), float(np.median(peaks))


def travel_for_viewport(viewport_width: float = 360.0) -> float:
    body_w = max(300.0, min(400.0, float(viewport_width) - 40.0))
    return body_w - 56.0


def distance_for_angle(rel_deg: float, viewport_width: float = 360.0) -> float:
    return travel_for_viewport(viewport_width) * ((float(rel_deg) % 360.0) / 360.0)

