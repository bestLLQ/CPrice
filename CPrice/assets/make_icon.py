"""Generate the CPrice app icon (PNG / ICNS / ICO) with Pillow.

Design: rounded squircle in deep-navy→teal gradient, a white price tag with a
rising orange trend arrow. Rendered at 4x and downsampled for clean edges.
"""
from __future__ import annotations

import math
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

HERE = Path(__file__).resolve().parent
S = 4096            # supersampled canvas
OUT = 1024          # final size
MARGIN = int(S * 0.055)

NAVY = (13, 38, 60)
TEAL = (0, 178, 156)
ORANGE = (255, 128, 54)
WHITE = (255, 255, 255)


def gradient(size: int) -> Image.Image:
    small = 96
    img = Image.new("RGB", (small, small))
    px = img.load()
    for y in range(small):
        for x in range(small):
            t = (x + y) / (2 * (small - 1))
            t = t ** 0.92
            r = int(NAVY[0] + (TEAL[0] - NAVY[0]) * t)
            g = int(NAVY[1] + (TEAL[1] - NAVY[1]) * t)
            b = int(NAVY[2] + (TEAL[2] - NAVY[2]) * t)
            px[x, y] = (r, g, b)
    return img.resize((size, size), Image.BICUBIC)


def squircle_mask(size: int, radius_ratio: float = 0.235) -> Image.Image:
    """Rounded-rect mask approximating the macOS squircle."""
    m = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=int(size * radius_ratio), fill=255)
    return m


def tag_layer(size: int) -> tuple[Image.Image, Image.Image]:
    """White price tag (rotated) with a rising chart arrow inside."""
    w, h = int(size * 0.615), int(size * 0.395)
    layer = Image.new("RGBA", (int(w * 1.5), int(h * 1.6)), (0, 0, 0, 0))
    mask = Image.new("L", layer.size, 0)
    md = ImageDraw.Draw(mask)
    cx, cy = layer.size[0] // 2, layer.size[1] // 2
    tip = int(h * 0.34)
    x0 = cx - w // 2
    md.polygon([(x0, cy), (x0 + tip, cy - h // 2), (cx + w // 2, cy - h // 2),
                (cx + w // 2, cy + h // 2), (x0 + tip, cy + h // 2)], fill=255)
    # soften every corner (including the tip) uniformly
    mask = mask.filter(ImageFilter.GaussianBlur(h * 0.055)).point(lambda v: 255 if v > 132 else 0)
    md = ImageDraw.Draw(mask)
    # punch the hanging hole
    hx = x0 + tip * 0.58
    hr = int(h * 0.075)
    md.ellipse([hx - hr, cy - hr, hx + hr, cy + hr], fill=0)
    layer.paste(Image.new("RGBA", layer.size, WHITE + (255,)), (0, 0), mask)

    # trend polyline + arrow head (drawn in tag space, rotates together)
    line = ImageDraw.Draw(layer)
    pts = [
        (cx - int(w * 0.20), cy + int(h * 0.17)),
        (cx - int(w * 0.06), cy - int(h * 0.02)),
        (cx + int(w * 0.05), cy + int(h * 0.08)),
        (cx + int(w * 0.20), cy - int(h * 0.20)),
    ]
    lw = int(size * 0.030)
    line.line(pts, fill=ORANGE + (255,), width=lw, joint="curve")
    for p in (pts[0], pts[-1]):
        line.ellipse([p[0] - lw // 2, p[1] - lw // 2, p[0] + lw // 2, p[1] + lw // 2],
                     fill=ORANGE + (255,))
    ax, ay = pts[-1]
    al = int(size * 0.085)
    line.polygon([(ax + int(al * 0.42), ay - int(al * 0.42)),
                  (ax - int(al * 0.30), ay - int(al * 0.34)),
                  (ax + int(al * 0.34), ay + int(al * 0.30))], fill=ORANGE + (255,))
    return layer.rotate(15, resample=Image.BICUBIC, expand=False), mask


def build(size: int = S) -> Image.Image:
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))

    inner = size - 2 * MARGIN
    body = gradient(inner).convert("RGBA")
    # soft top-left highlight
    glow = Image.new("L", (inner, inner), 0)
    gd = ImageDraw.Draw(glow)
    gd.ellipse([-inner * 0.35, -inner * 0.55, inner * 0.95, inner * 0.45], fill=46)
    glow = glow.filter(ImageFilter.GaussianBlur(inner * 0.12))
    body = Image.composite(Image.new("RGBA", body.size, (255, 255, 255, 255)), body, glow.point(lambda v: v // 3))

    mask = squircle_mask(inner)
    squircle = Image.new("RGBA", (inner, inner), (0, 0, 0, 0))
    squircle.paste(body, (0, 0), mask)

    # drop shadow
    shadow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sh = Image.new("L", (inner, inner), 0)
    ImageDraw.Draw(sh).rounded_rectangle([0, 0, inner - 1, inner - 1], radius=int(inner * 0.235), fill=90)
    shadow.paste(Image.new("RGBA", (inner, inner), (0, 0, 0, 255)), (MARGIN, MARGIN + int(size * 0.012)), sh)
    shadow = shadow.filter(ImageFilter.GaussianBlur(size * 0.018))
    canvas.alpha_composite(shadow)
    canvas.alpha_composite(squircle, (MARGIN, MARGIN))

    tag, _ = tag_layer(size)
    canvas.alpha_composite(tag, ((size - tag.size[0]) // 2, (size - tag.size[1]) // 2))
    return canvas


def main() -> int:
    big = build(S)
    icon = big.resize((OUT, OUT), Image.LANCZOS)
    png = HERE / "icon-1024.png"
    icon.save(png)

    # ICO (Windows)
    ico_sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)]
    icon.save(HERE / "CPrice.ico", sizes=ico_sizes)

    # ICNS (macOS)
    iconset = HERE / "CPrice.iconset"
    iconset.mkdir(exist_ok=True)
    for pt in (16, 32, 128, 256, 512):
        for scale, suffix in ((1, ""), (2, "@2x")):
            px = pt * scale
            icon.resize((px, px), Image.LANCZOS).save(iconset / f"icon_{pt}x{pt}{suffix}.png")
    if sys.platform == "darwin":
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(HERE / "CPrice.icns")], check=True)
    print("icon written:", png)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
