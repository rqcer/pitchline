"""Render the Pitchline app icon (1024px, anti-aliased) and build icon.icns with iconutil.

usage: python make_icon.py OUT_DIR      (needs numpy; writes OUT_DIR/icon.png and OUT_DIR/icon.icns)
"""

import struct
import subprocess
import sys
import zlib
from pathlib import Path

import numpy as np

S = 1024
BODY = 824
OFF = (S - BODY) / 2
K = BODY / 64.0  # the logo is designed on a 64-unit grid


def png_bytes(rgba: np.ndarray) -> bytes:
    h, w, _ = rgba.shape
    raw = b"".join(b"\x00" + rgba[y].tobytes() for y in range(h))

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


yy, xx = np.mgrid[0:S, 0:S].astype(np.float64) + 0.5


def g(x):  # grid units -> pixels
    return OFF + x * K


def sd_round_rect(cx, cy, hw, hh, r):
    qx = np.abs(xx - cx) - (hw - r)
    qy = np.abs(yy - cy) - (hh - r)
    outside = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0))
    inside = np.minimum(np.maximum(qx, qy), 0)
    return outside + inside - r


def cover(sd, aa=1.0):
    return np.clip(0.5 - sd / aa, 0.0, 1.0)


def bezier(p0, p1, p2, p3, n=40):
    t = np.linspace(0, 1, n)[:, None]
    return ((1 - t) ** 3) * p0 + 3 * ((1 - t) ** 2) * t * p1 + 3 * (1 - t) * t ** 2 * p2 + t ** 3 * p3


def sd_polyline(pts):
    d = np.full(xx.shape, np.inf)
    for a, b in zip(pts[:-1], pts[1:]):
        ab = b - a
        L2 = float(ab @ ab) or 1e-9
        t = np.clip(((xx - a[0]) * ab[0] + (yy - a[1]) * ab[1]) / L2, 0, 1)
        px, py = a[0] + t * ab[0], a[1] + t * ab[1]
        d = np.minimum(d, np.hypot(xx - px, yy - py))
    return d


def over(dst, color, alpha):
    a = alpha[..., None]
    dst[..., :3] = dst[..., :3] * (1 - a) + np.asarray(color, dtype=np.float64) * a
    dst[..., 3:] = dst[..., 3:] * (1 - a) + a
    return dst


def main(out: Path):
    out.mkdir(parents=True, exist_ok=True)
    img = np.zeros((S, S, 4))
    # Body: rounded square with a vertical dark gradient and a faint rim.
    body_sd = sd_round_rect(S / 2, S / 2, BODY / 2, BODY / 2, 186)
    t = np.clip((yy - OFF) / BODY, 0, 1)[..., None]
    top, bot = np.array([0.105, 0.125, 0.18]), np.array([0.043, 0.051, 0.071])
    base = np.concatenate([top * (1 - t) + bot * t, np.ones((S, S, 1))], axis=2)
    a = cover(body_sd)
    img = base * a[..., None]
    rim = cover(np.abs(body_sd + 2) - 1.5) * 0.12
    img = over(img, (1, 1, 1), rim * a)
    # Note bars.
    for x, y, w, h in ((10, 38, 14, 6), (26, 26, 12, 6), (40, 18, 14, 6)):
        sd = sd_round_rect(g(x + w / 2), g(y + h / 2), w * K / 2, h * K / 2, 3 * K)
        img = over(img, (1, 1, 1), cover(sd) * 0.2)
    # Pitch curve (same path as web/img/icon.svg), cyan -> violet gradient with a soft glow.
    P = lambda x, y: np.array([g(x), g(y)])  # noqa: E731
    segs = [
        (P(8, 43), P(14, 43), P(16, 42), P(20, 39)),
        (P(20, 39), P(24, 36), P(26, 29), P(32, 28)),
        (P(32, 28), P(38, 27), P(40, 30), P(43, 24)),
        (P(43, 24), P(46, 18), P(49, 18), P(56, 18)),
    ]
    pts = np.concatenate([bezier(*s) for s in segs])
    dist = sd_polyline(pts)
    width = 4.6 * K / 2
    grad_t = np.clip(((xx - g(8)) + (g(43) - yy) * 0.3) / (g(56) - g(8)), 0, 1)[..., None]
    c0, c1 = np.array([0.133, 0.827, 0.933]), np.array([0.486, 0.424, 1.0])
    col = c0 * (1 - grad_t) + c1 * grad_t
    glow = np.exp(-np.maximum(dist - width, 0) ** 2 / (2 * (0.06 * BODY) ** 2)) * 0.35 * a
    img[..., :3] = img[..., :3] * (1 - glow[..., None]) + col * glow[..., None]
    line = cover(dist - width, 1.5) * a
    img[..., :3] = img[..., :3] * (1 - line[..., None]) + col * line[..., None]
    rgba = (np.clip(img, 0, 1) * 255 + 0.5).astype(np.uint8)
    (out / "icon.png").write_bytes(png_bytes(rgba))

    iconset = out / "icon.iconset"
    iconset.mkdir(exist_ok=True)
    levels = {1024: img}
    cur = img
    size = 1024
    while size > 16:
        cur = cur.reshape(size // 2, 2, size // 2, 2, 4).mean(axis=(1, 3))
        size //= 2
        levels[size] = cur
    for base_size in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            px = base_size * scale
            arr = (np.clip(levels[px], 0, 1) * 255 + 0.5).astype(np.uint8)
            name = f"icon_{base_size}x{base_size}{'@2x' if scale == 2 else ''}.png"
            (iconset / name).write_bytes(png_bytes(arr))
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(out / "icon.icns")], check=True)
    print("wrote", out / "icon.icns")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "build"))
