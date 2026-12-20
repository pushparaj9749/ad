#!/usr/bin/env python3
"""Sample images from a trained checkpoint (DDIM + classifier-free guidance).

    python -m imggen.sample --ckpt imggen/runs/main/ckpt_latest.npz

Writes: `montage.png` (first frame grid, per class), `showcase.png`
(one large upscaled sample per class) and `denoise.gif` (the DDIM
generation trajectory, 4 classes side by side).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import jax
import jax.numpy as jnp
from PIL import Image

try:
    from . import data
    from videogen import model
except ImportError:
    import data
    from videogen import model


def _predict_x0(params, x, t_b, y_c, y_u, cfg, groups):
    """One CFG x0 prediction (cond+uncond batched into a single call)."""
    xin = jnp.concatenate([x, x], axis=0)
    yin = jnp.concatenate([y_c, y_u], axis=0)
    tin = jnp.concatenate([t_b, t_b], axis=0)
    x0_all = model.apply_unet(params, xin, tin, yin, groups=groups)
    x0_c, x0_u = jnp.split(x0_all, 2, axis=0)
    x0 = x0_u + cfg * (x0_c - x0_u)
    return jnp.clip(x0, -1.0, 1.0)


def _to_uint8(v: np.ndarray) -> np.ndarray:
    """(B,3,H,W) in [-1,1] -> (B,H,W,3) uint8."""
    v = np.transpose(np.clip((v + 1.0) * 127.5, 0, 255), (0, 2, 3, 1))
    return v.astype(np.uint8)


def main() -> None:
    ap = argparse.ArgumentParser(description="DDIM sampling for imggen")
    ap.add_argument("--ckpt", type=str, default="imggen/runs/main/ckpt_latest.npz")
    ap.add_argument("--out", type=str, default="imggen/samples")
    ap.add_argument("--per-class", type=int, default=4)
    ap.add_argument("--ddim", type=int, default=60)
    ap.add_argument("--cfg", type=float, default=2.0)
    ap.add_argument("--sampler", choices=("ancestral", "ddim"),
                    default="ancestral",
                    help="ancestral injects fresh noise each step (default); "
                         "ddim is deterministic (eta=0)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--no-gif", action="store_true")
    args = ap.parse_args()

    ckpt = Path(args.ckpt)
    config = json.loads((ckpt.parent / "config.json").read_text())
    _, ema, _, step, _ = model.load_ckpt(ckpt)
    print(f"[sample] {ckpt} (step {int(step)}), cfg={args.cfg}, "
          f"ddim={args.ddim}")

    n_cls = config["num_classes"]
    n = args.per_class
    total = n_cls * n
    frame = config["frame"]
    in_ch = config["in_ch"]
    groups = config["groups"]
    names = config.get("class_names", [str(i) for i in range(n_cls)])

    key = jax.random.PRNGKey(args.seed)
    x = jax.random.normal(key, (total, in_ch, frame, frame))
    y_c = jnp.asarray(np.repeat(np.arange(n_cls), n), jnp.int32)
    y_u = jnp.full((total,), n_cls, jnp.int32)
    acp = jnp.asarray(model.ALPHAS_CUMPROD)

    ts = np.unique(np.linspace(model.TIMESTEPS - 1, 0,
                               args.ddim + 1).round().astype(np.int32))[::-1]
    traj_frames = []                    # first sample of each class, per save
    record_every = max(1, (len(ts) - 1) // 10)
    picks = np.arange(0, total, n)      # indices [0, per, 2*per, 3*per]
    betas = model.BETAS

    for i in range(len(ts) - 1):
        t_cur, t_next = int(ts[i]), int(ts[i + 1])
        t_b = jnp.full((total,), t_cur, jnp.int32)
        x0 = _predict_x0(ema, x, t_b, y_c, y_u, args.cfg, groups)
        a_c, a_n = acp[t_cur], acp[t_next]
        eps = (x - jnp.sqrt(a_c) * x0) / jnp.sqrt(1.0 - a_c)
        if args.sampler == "ancestral" and t_cur > 0:
            # DDPM ancestral: fresh noise each step breaks the posterior-mean
            # averaging that otherwise keeps generated detail mushy
            sigma = np.sqrt(float(betas[t_cur]) * (1.0 - a_n) / (1.0 - a_c))
            z = np.asarray(jax.random.normal(
                jax.random.PRNGKey(args.seed * 1000 + i), x.shape))
            x = (np.sqrt(a_n) * x0
                 + np.sqrt(max(1.0 - a_n - sigma ** 2, 0.0)) * eps
                 + sigma * z)
        else:
            x = jnp.sqrt(a_n) * x0 + jnp.sqrt(1.0 - a_n) * eps
        if not args.no_gif and (i % record_every == 0 or i == len(ts) - 2):
            tile = _to_uint8(np.asarray(x)[picks])          # (C,H,W,3)
            traj_frames.append(np.concatenate(list(tile), axis=1))
        if (i + 1) % 20 == 0:
            print(f"[sample] ddim {i + 1}/{len(ts) - 1}", flush=True)

    t0 = jnp.zeros((total,), jnp.int32)
    x0 = _predict_x0(ema, x, t0, y_c, y_u, args.cfg, groups)
    v = _to_uint8(np.asarray(x0))                           # (B,H,W,3)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    written = []

    # montage: rows = classes, cols = samples
    grid = np.concatenate(
        [np.concatenate([v[c * n + j] for j in range(n)], axis=1)
         for c in range(n_cls)], axis=0)
    Image.fromarray(grid).resize((grid.shape[1] * 6, grid.shape[0] * 6),
                                 Image.NEAREST).save(out / "montage.png")
    written.append(out / "montage.png")

    # showcase: one large sample per class, upscaled 8x
    big = np.concatenate([v[c * n] for c in range(n_cls)], axis=1)
    Image.fromarray(big).resize((big.shape[1] * 8, big.shape[0] * 8),
                                Image.NEAREST).save(out / "showcase.png")
    written.append(out / "showcase.png")

    # generation trajectory gif
    if traj_frames and not args.no_gif:
        imgs = [Image.fromarray(f) for f in traj_frames]
        p = out / "denoise.gif"
        imgs[0].save(p, save_all=True, append_images=imgs[1:],
                    duration=140, loop=0)
        written.append(p)

    for p in written:
        print(f"[sample] wrote {p}", flush=True)


if __name__ == "__main__":
    main()
