"""Synthetic RGB image dataset: flower / smiley / heart / star.

Every sample renders one anti-aliased shape class with a random hue,
scale, rotation and jittered position on a dark complementary
background. Deterministic given (class, seed), never stored on disk.

Pixel convention: float32 RGB in [-1, 1], shape (H, W, 3).
"""

from __future__ import annotations

import numpy as np

NUM_CLASSES = 4
CLASS_NAMES = ("flower", "smiley", "heart", "star")
FRAME_SIZE = 32
SOFT_PX = 1.5               # anti-aliasing width in pixels

# Per-class FIXED palettes (small jitter only). Random hues would average
# out in the diffusion prior ("posterior mean") into gray mush that the
# sampling chain can never turn back into a colored shape — a fixed
# prototype ghost gives the chain something strong to bootstrap from.
# bg = (hue, sat_lo, sat_hi) dark background family per class.
_PALETTE = {
    # kind: (shape hue, jitter, sat, val), bg (hue, jitter), optional center
    0: dict(hue=0.92, hj=0.08, sat=(0.8, 1.0), val=(0.75, 0.95),
            bg=(0.33, 0.10), center=0.13),
    1: dict(hue=0.14, hj=0.05, sat=(0.8, 1.0), val=(0.8, 0.97),
            bg=(0.75, 0.10)),
    2: dict(hue=0.98, hj=0.06, sat=(0.8, 1.0), val=(0.75, 0.95),
            bg=(0.60, 0.10)),
    3: dict(hue=0.11, hj=0.06, sat=(0.8, 1.0), val=(0.8, 1.0),
            bg=(0.50, 0.10)),
}


def _hsv_to_rgb(h, s, v) -> np.ndarray:
    """Vectorised HSV->RGB; h,s,v broadcastable arrays in [0,1]."""
    h = np.mod(h, 1.0)
    i = np.floor(h * 6.0).astype(np.int32) % 6
    f = h * 6.0 - np.floor(h * 6.0)
    p = v * (1.0 - s)
    q = v * (1.0 - f * s)
    t = v * (1.0 - (1.0 - f) * s)
    r = np.select([i == 0, i == 1, i == 2, i == 3, i == 4, i == 5],
                  [v, q, p, p, t, v])
    g = np.select([i == 0, i == 1, i == 2, i == 3, i == 4, i == 5],
                  [t, v, v, q, p, p])
    b = np.select([i == 0, i == 1, i == 2, i == 3, i == 4, i == 5],
                  [p, p, t, v, v, q])
    return np.stack([r, g, b], axis=-1)


def _aa(d_inside: np.ndarray, soft: float) -> np.ndarray:
    """Signed distance (positive INSIDE) -> anti-aliased alpha in [0,1]."""
    return np.clip(0.5 + d_inside / soft, 0.0, 1.0)


def _disc(X, Y, cx, cy, r, soft):
    return _aa(r - np.hypot(X - cx, Y - cy), soft)


def _ellipse(X, Y, cx, cy, a, b, rot, soft):
    ct, st = np.cos(rot), np.sin(rot)
    dx, dy = X - cx, Y - cy
    xr = ct * dx + st * dy
    yr = -st * dx + ct * dy
    q = np.hypot(xr / a, yr / b)
    return _aa((1.0 - q) * min(a, b), soft)


def _tri_inside(X, Y, p0, p1, p2):
    """Signed inside distance of a convex triangle (positive inside)."""
    gx = (p0[0] + p1[0] + p2[0]) / 3.0
    gy = (p0[1] + p1[1] + p2[1]) / 3.0
    d = np.full_like(X, np.inf)
    for a, b in ((p0, p1), (p1, p2), (p2, p0)):
        mx, my = 0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1])
        nx, ny = gx - mx, gy - my
        n = np.hypot(nx, ny)
        nx, ny = nx / n, ny / n
        d = np.minimum(d, (X - a[0]) * nx + (Y - a[1]) * ny)
    return d


def _star(X, Y, cx, cy, r_out, r_in, rot, soft):
    """5-point star via triangle fan from the centre (exact + AA)."""
    angs = rot + np.arange(10) * (np.pi / 5.0)
    radii = np.where(np.arange(10) % 2 == 0, r_out, r_in)
    vx = cx + radii * np.cos(angs)
    vy = cy - radii * np.sin(angs)          # screen y grows downward
    d = np.full_like(X, -np.inf)
    for k in range(10):
        k2 = (k + 1) % 10
        d = np.maximum(d, _tri_inside(X, Y, (cx, cy),
                                      (vx[k], vy[k]), (vx[k2], vy[k2])))
    return _aa(d, soft)


def _heart(X, Y, cx, cy, s, rot, soft):
    """Implicit heart (x^2+y^2-1)^3 - x^2 y^3 <= 0, y up."""
    ct, st = np.cos(rot), np.sin(rot)
    dx, dy = X - cx, Y - cy
    xr = (ct * dx + st * dy) / s
    yr = (-st * dx + ct * dy) / s           # to math coords (y up)
    f = (xr * xr + yr * yr - 1.0) ** 3 - (xr * xr) * (yr ** 3)
    return _aa(-f / 2.5, soft)              # 2.5 ~ |grad f| near boundary


def _paint(rgb, alpha, color):
    return rgb * (1.0 - alpha[..., None]) + color * alpha[..., None]


def make_image(kind: int, seed: int, size: int = FRAME_SIZE) -> np.ndarray:
    """Render one image -> float32 (H, W, 3) in [-1, 1]."""
    rng = np.random.default_rng(seed)
    soft = SOFT_PX * 2.0 / size             # pixels -> normalised units
    pal = _PALETTE[kind]

    # dark per-class background + fixed-family vivid foreground
    h_bg = (pal["bg"][0] + float(rng.uniform(-pal["bg"][1],
                                              pal["bg"][1]))) % 1.0
    bg = _hsv_to_rgb(h_bg, float(rng.uniform(0.4, 0.65)),
                     float(rng.uniform(0.06, 0.16)))
    rgb = np.empty((size, size, 3), np.float32)
    rgb[:] = bg

    Y, X = np.mgrid[0:size, 0:size].astype(np.float32)
    X = (X + 0.5 - size / 2) / (size / 2)
    Y = (Y + 0.5 - size / 2) / (size / 2)

    cx = float(rng.uniform(-0.08, 0.08))
    cy = float(rng.uniform(-0.08, 0.08))
    scale = float(rng.uniform(0.85, 1.15))
    hue = (pal["hue"] + float(rng.uniform(-pal["hj"], pal["hj"]))) % 1.0
    color = _hsv_to_rgb(hue, float(rng.uniform(*pal["sat"])),
                        float(rng.uniform(*pal["val"])))

    if kind == 0:                                   # flower
        n_pet = int(rng.integers(5, 9))
        rot = float(rng.uniform(0.0, 2 * np.pi))
        r = 0.42 * scale
        alpha = np.zeros((size, size), np.float32)
        for i in range(n_pet):
            phi = rot + 2.0 * np.pi * i / n_pet
            pcx = cx + 0.48 * r * np.cos(phi)
            pcy = cy - 0.48 * r * np.sin(phi)
            alpha = np.maximum(alpha, _ellipse(X, Y, pcx, pcy,
                                               0.42 * r, 0.20 * r, phi, soft))
        rgb = _paint(rgb, alpha, color)
        center = _hsv_to_rgb((pal["center"] + float(rng.uniform(-0.04, 0.04)))
                             % 1.0, 0.95, 0.97)
        rgb = _paint(rgb, _disc(X, Y, cx, cy, 0.17 * r / 0.42, soft), center)

    elif kind == 1:                                 # smiley
        r = 0.36 * scale
        rgb = _paint(rgb, _disc(X, Y, cx, cy, r, soft), color)
        feat = _hsv_to_rgb(0.07, 0.3, 0.10)         # near-black features
        ex, ey, er = 0.14 * scale, 0.12 * scale, 0.06 * scale
        rgb = _paint(rgb, _disc(X, Y, cx - ex, cy - ey, er, soft), feat)
        rgb = _paint(rgb, _disc(X, Y, cx + ex, cy - ey, er, soft), feat)
        # smile: lower half of a ring
        mr, mw = 0.20 * scale, 0.05 * scale
        d_ring = np.abs(np.hypot(X - cx, Y - cy - 0.04 * scale) - mr)
        smile = _aa(mw - d_ring, soft)
        smile *= np.clip((Y - cy) / (0.08 * scale), 0.0, 1.0)
        rgb = _paint(rgb, smile, feat)

    elif kind == 2:                                 # heart
        s = 0.44 * scale
        rot = float(rng.uniform(-0.3, 0.3))
        rgb = _paint(rgb, _heart(X, Y, cx, cy, s, rot, soft), color)

    else:                                           # star
        r_out = 0.46 * scale
        r_in = r_out * float(rng.uniform(0.42, 0.52))
        # restricted rotation: a fully rotation-averaged star prior is a
        # featureless disk, which the sampling chain can't bootstrap from
        rot = float(rng.uniform(-0.5, 0.5))
        rgb = _paint(rgb, _star(X, Y, cx, cy, r_out, r_in, rot, soft), color)

    return (rgb * 2.0 - 1.0).astype(np.float32)


def sample_batch(rng: np.random.Generator, batch_size: int,
                 size: int = FRAME_SIZE):
    """Random minibatch -> x (B, H, W, 3) float32, y (B,) int32."""
    x = np.empty((batch_size, size, size, 3), np.float32)
    y = rng.integers(0, NUM_CLASSES, size=batch_size, dtype=np.int32)
    for i in range(batch_size):
        x[i] = make_image(int(y[i]), int(rng.integers(0, 2**31)), size)
    return x, y


if __name__ == "__main__":
    from PIL import Image

    rows = []
    for c in range(NUM_CLASSES):
        tiles = []
        for s in range(4):
            img = (make_image(c, seed=100 * c + s) + 1.0) * 127.5
            tiles.append(img.astype(np.uint8))
        rows.append(np.concatenate(tiles, axis=1))
    grid = np.concatenate(rows, axis=0)
    Image.fromarray(grid).resize((grid.shape[1] * 5, grid.shape[0] * 5),
                                 Image.NEAREST).save("imggen/data_preview.png")
    print("wrote imggen/data_preview.png", grid.shape)
