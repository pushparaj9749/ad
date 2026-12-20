#!/usr/bin/env python3
"""Sample videos from a trained checkpoint (DDIM + classifier-free guidance).

    python -m videogen.sample --ckpt videogen/runs/main/ckpt_latest.npz

Writes, per class: a side-by-side grid video (.gif + .mp4), plus two
contact-sheet PNGs (first frame of every sample / motion strip).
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
    from . import data, model
except ImportError:
    import data, model

import imageio.v2 as imageio


def _predict_x0(params, x, t_b, y_c, y_u, cfg, groups):
    """One CFG x0 prediction (cond+uncond batched into a single call)."""
    xin = jnp.concatenate([x, x], axis=0)
    yin = jnp.concatenate([y_c, y_u], axis=0)
    tin = jnp.concatenate([t_b, t_b], axis=0)
    x0_all = model.apply_unet(params, xin, tin, yin, groups=groups)
    x0_c, x0_u = jnp.split(x0_all, 2, axis=0)
    x0 = x0_u + cfg * (x0_c - x0_u)
    return jnp.clip(x0, -1.0, 1.0)


def main() -> None:
    ap = argparse.ArgumentParser(description="DDIM sampling for videogen")
    ap.add_argument("--ckpt", type=str, default="videogen/runs/main/ckpt_latest.npz")
    ap.add_argument("--out", type=str, default="videogen/samples")
    ap.add_argument("--per-class", type=int, default=4)
    ap.add_argument("--ddim", type=int, default=60)
    ap.add_argument("--cfg", type=float, default=2.0)
    ap.add_argument("--fps", type=int, default=8)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--no-gif", action="store_true")
    ap.add_argument("--no-mp4", action="store_true")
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
    for i in range(len(ts) - 1):
        t_cur, t_next = int(ts[i]), int(ts[i + 1])
        t_b = jnp.full((total,), t_cur, jnp.int32)
        x0 = _predict_x0(ema, x, t_b, y_c, y_u, args.cfg, groups)
        a_c, a_n = acp[t_cur], acp[t_next]
        # derive eps from the x0 estimate, then DDIM step (eta = 0)
        eps = (x - jnp.sqrt(a_c) * x0) / jnp.sqrt(1.0 - a_c)
        x = jnp.sqrt(a_n) * x0 + jnp.sqrt(1.0 - a_n) * eps
        if (i + 1) % 20 == 0:
            print(f"[sample] ddim {i + 1}/{len(ts) - 1}", flush=True)

    # final x0 prediction at t = 0
    t0 = jnp.zeros((total,), jnp.int32)
    x0 = _predict_x0(ema, x, t0, y_c, y_u, args.cfg, groups)

    v = np.clip((np.asarray(x0) + 1.0) * 127.5, 0, 255).astype(np.uint8)
    # v: (total, T, H, W)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    written = []

    for c in range(n_cls):
        block = v[c * n:(c + 1) * n]                     # (n, T, H, W)
        grid = np.concatenate(list(block), axis=2)       # (T, H, n*W)
        name = f"class{c}_{names[c]}"
        if not args.no_gif:
            imgs = [Image.fromarray(grid[t]) for t in range(grid.shape[0])]
            p = out / f"{name}.gif"
            imgs[0].save(p, save_all=True, append_images=imgs[1:],
                        duration=int(round(1000 / args.fps)), loop=0)
            written.append(p)
        if not args.no_mp4:
            rgb = np.repeat(grid[..., None], 3, axis=-1)  # (T, H, W, 3)
            p = out / f"{name}.mp4"
            imageio.mimwrite(p, rgb, fps=args.fps, macro_block_size=1)
            written.append(p)

    # contact sheets: first frame of every sample, and a motion strip
    scale = 6
    first = np.concatenate(
        [np.concatenate([v[c * n + j, 0] for j in range(n)], axis=1)
         for c in range(n_cls)], axis=0)
    Image.fromarray(first).resize(
        (first.shape[1] * scale, first.shape[0] * scale),
        Image.NEAREST).save(out / "montage.png")
    written.append(out / "montage.png")

    motion = np.concatenate(
        [np.concatenate([v[c * n, t] for t in (0, 5, 10, 15)], axis=1)
         for c in range(n_cls)], axis=0)
    Image.fromarray(motion).resize(
        (motion.shape[1] * scale, motion.shape[0] * scale),
        Image.NEAREST).save(out / "motion.png")
    written.append(out / "motion.png")

    for p in written:
        print(f"[sample] wrote {p}", flush=True)


if __name__ == "__main__":
    main()
