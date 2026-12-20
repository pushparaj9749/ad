"""Synthetic video dataset: one shape moving and bouncing in a small frame.

Each clip shows a single anti-aliased shape (circle / square / triangle)
moving with constant velocity and reflecting elastically off the frame
borders. Clips are deterministic given (class, seed), cheap to render and
never need to be stored on disk.

Pixel convention: intensity in [0, 1] (1 = shape, 0 = background),
returned as float32 in [-1, 1] with shape (T, H, W, 1).
"""

from __future__ import annotations

import numpy as np

NUM_CLASSES = 3
CLASS_NAMES = ("circle", "square", "triangle")
CLIP_LEN = 16          # frames per clip  ( == model input channels )
FRAME_SIZE = 32        # H = W
SOFT_EDGE = 1.4        # anti-aliasing width in pixels


def _signed_distance(kind: int, X, Y, cx: float, cy: float, r: float):
    """Signed distance to the shape outline; positive OUTSIDE."""
    if kind == 0:  # circle
        return np.sqrt((X - cx) ** 2 + (Y - cy) ** 2) - r
    if kind == 1:  # axis-aligned square (Chebyshev distance)
        return np.maximum(np.abs(X - cx), np.abs(Y - cy)) - r
    # equilateral triangle, circumradius r, one vertex pointing "up"
    angs = np.deg2rad(np.array([90.0, 210.0, 330.0]))
    vx = cx + r * np.cos(angs)
    vy = cy - r * np.sin(angs)          # screen y grows downward
    # half-plane distance: min over edges (positive INSIDE, negative outside)
    d = np.full_like(X, np.inf)
    for k in range(3):
        k2 = (k + 1) % 3
        mx, my = 0.5 * (vx[k] + vx[k2]), 0.5 * (vy[k] + vy[k2])
        nx, ny = cx - mx, cy - my        # inward normal (towards centroid)
        n = np.hypot(nx, ny)
        nx, ny = nx / n, ny / n
        d = np.minimum(d, (X - vx[k]) * nx + (Y - vy[k]) * ny)
    return -d                            # positive outside


def make_clip(kind: int, seed: int, clip_len: int = CLIP_LEN,
              size: int = FRAME_SIZE) -> np.ndarray:
    """Render one clip -> float32 (T, H, W, 1) in [-1, 1]."""
    rng = np.random.default_rng(seed)
    r = float(rng.uniform(4.0, 6.5))
    lo, hi = r + 1.0, size - r - 1.0
    x = float(rng.uniform(lo, hi))
    y = float(rng.uniform(lo, hi))
    speed = float(rng.uniform(1.0, 2.5))
    ang = float(rng.uniform(0.0, 2.0 * np.pi))
    vx, vy = speed * np.cos(ang), speed * np.sin(ang)

    xs = np.empty(clip_len, np.float32)
    ys = np.empty(clip_len, np.float32)
    for i in range(clip_len):
        xs[i], ys[i] = x, y
        x += vx
        y += vy
        # single-bounce reflection is exact here: speed < gap between walls
        if x < lo:
            x, vx = 2.0 * lo - x, -vx
        elif x > hi:
            x, vx = 2.0 * hi - x, -vx
        if y < lo:
            y, vy = 2.0 * lo - y, -vy
        elif y > hi:
            y, vy = 2.0 * hi - y, -vy

    Y, X = np.mgrid[0:size, 0:size].astype(np.float32)
    frames = np.empty((clip_len, size, size), np.float32)
    for i in range(clip_len):
        d = _signed_distance(kind, X, Y, float(xs[i]), float(ys[i]), r)
        alpha = np.clip(0.5 - d / SOFT_EDGE, 0.0, 1.0)
        frames[i] = alpha * 2.0 - 1.0
    return frames[..., None]


def sample_batch(rng: np.random.Generator, batch_size: int,
                 clip_len: int = CLIP_LEN, size: int = FRAME_SIZE):
    """Random minibatch -> x (B, T, H, W, 1) float32, y (B,) int32."""
    x = np.empty((batch_size, clip_len, size, size, 1), np.float32)
    y = rng.integers(0, NUM_CLASSES, size=batch_size, dtype=np.int32)
    for i in range(batch_size):
        x[i] = make_clip(int(y[i]), int(rng.integers(0, 2**31)), clip_len, size)
    return x, y


if __name__ == "__main__":
    # quick visual check of the dataset
    from PIL import Image

    rows = []
    for c in range(NUM_CLASSES):
        clip, _ = make_clip(c, seed=c), None
        strip = np.concatenate(
            [((clip[t, ..., 0] + 1) * 127.5).astype(np.uint8)
             for t in (0, 5, 10, 15)], axis=1)
        rows.append(strip)
    grid = np.concatenate(rows, axis=0)
    img = Image.fromarray(grid).resize(
        (grid.shape[1] * 6, grid.shape[0] * 6), Image.NEAREST)
    img.save("videogen/data_preview.png")
    print("wrote videogen/data_preview.png", img.size)
