#!/usr/bin/env python3
"""Train the tiny video diffusion model.

    python -m videogen.train --steps 6000 --out videogen/runs/main

Data is rendered on the fly (never stored). Checkpoints (params + EMA +
optimizer state) are written to <out>/ckpt_latest.npz; architecture config
to <out>/config.json. Re-running with --resume continues training.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import jax
import jax.numpy as jnp
import optax

try:
    from . import data, model
except ImportError:                      # allow `python videogen/train.py`
    import data, model


def main() -> None:
    ap = argparse.ArgumentParser(description="Train the video diffusion model")
    ap.add_argument("--steps", type=int, default=6000)
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--base", type=int, default=32)
    ap.add_argument("--emb-dim", type=int, default=128)
    ap.add_argument("--ema", type=float, default=0.999)
    ap.add_argument("--p-uncond", type=float, default=0.1,
                    help="label-drop probability for classifier-free guidance")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", type=str, default="videogen/runs/main")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--log-every", type=int, default=50)
    ap.add_argument("--save-every", type=int, default=1000)
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    config = {
        "in_ch": data.CLIP_LEN, "out_ch": data.CLIP_LEN,
        "base": args.base, "mults": [1, 2, 4], "n_res": 2,
        "emb_dim": args.emb_dim, "num_classes": data.NUM_CLASSES,
        "groups": 8, "clip_len": data.CLIP_LEN, "frame": data.FRAME_SIZE,
        "class_names": list(data.CLASS_NAMES), "target": "x0",
    }
    (out / "config.json").write_text(json.dumps(config, indent=2))

    key = jax.random.PRNGKey(args.seed)
    key, k_init = jax.random.split(key)
    params = model.init_unet(
        k_init, in_ch=config["in_ch"], out_ch=config["out_ch"],
        base=config["base"], mults=tuple(config["mults"]),
        n_res=config["n_res"], emb_dim=config["emb_dim"],
        num_classes=config["num_classes"], groups=config["groups"])
    ema = jax.tree.map(np.asarray, params)          # EMA starts at init
    print(f"[train] model parameters: {model.num_params(params):,}")

    schedule = optax.warmup_cosine_decay_schedule(
        init_value=1e-6, peak_value=args.lr, warmup_steps=200,
        decay_steps=max(args.steps, 201), end_value=args.lr * 0.05)
    optimizer = optax.chain(optax.clip_by_global_norm(1.0),
                            optax.adam(schedule))
    opt_state = optimizer.init(params)

    start_step = 0
    ckpt_path = out / "ckpt_latest.npz"
    if args.resume and ckpt_path.exists():
        params, ema, opt_state, step, key = model.load_ckpt(ckpt_path)
        start_step = int(step)
        print(f"[train] resumed from {ckpt_path} at step {start_step}")

    # -------------------------------------------------------- jitted step
    acp = jnp.asarray(model.ALPHAS_CUMPROD)
    null_id = jnp.int32(data.NUM_CLASSES)
    p_uncond, ema_decay, groups = args.p_uncond, args.ema, config["groups"]

    @jax.jit
    def train_step(params, opt_state, ema, key, x, y):
        key, kt, kn, kd = jax.random.split(key, 4)
        b = x.shape[0]
        t = jax.random.randint(kt, (b,), 0, model.TIMESTEPS)
        noise = jax.random.normal(kn, x.shape)
        a = acp[t].reshape(-1, 1, 1, 1)
        x_t = jnp.sqrt(a) * x + jnp.sqrt(1.0 - a) * noise
        drop = jax.random.uniform(kd, (b,)) < p_uncond
        y_ = jnp.where(drop, null_id, y)

        def loss_fn(p):
            # x0-parameterization: predict the CLEAN clip directly.
            # (eps-prediction needs near-Bayes-optimal accuracy at high t,
            # where 1/sqrt(alpha_bar) amplifies tiny errors catastrophically;
            # x0-pred is bounded and directly learns the data prior.)
            x0_hat = model.apply_unet(p, x_t, t, y_, groups=groups)
            return jnp.mean((x0_hat - x) ** 2)

        loss, grads = jax.value_and_grad(loss_fn)(params)
        updates, opt_state = optimizer.update(grads, opt_state, params)
        params = optax.apply_updates(params, updates)
        ema = jax.tree.map(lambda e, q: ema_decay * e + (1.0 - ema_decay) * q,
                           ema, params)
        return params, opt_state, ema, key, loss

    # ------------------------------------------------------------ the loop
    data_rng = np.random.default_rng(args.seed + 1)
    window: list[float] = []
    t_last = time.time()
    n_done = 0

    for s in range(start_step + 1, args.steps + 1):
        x, y = data.sample_batch(data_rng, args.batch)
        x = x[..., 0]          # (B,T,H,W,1) -> (B,T,H,W): frames = channels
        params, opt_state, ema, key, loss = train_step(
            params, opt_state, ema, key, x, y)
        window.append(float(loss))
        n_done += 1

        if s % args.log_every == 0 or s == args.steps:
            dt = time.time() - t_last
            rate = len(window) / max(dt, 1e-9)
            eta = (args.steps - s) / max(rate, 1e-9)
            print(f"[train] step {s:>5}/{args.steps}  "
                  f"loss {np.mean(window):.4f}  {rate:.2f} it/s  "
                  f"eta {eta / 60:5.1f} min", flush=True)
            window, t_last = [], time.time()

        if s % args.save_every == 0 or s == args.steps:
            model.save_ckpt(ckpt_path,
                            (params, ema, opt_state, jnp.int32(s), key))
            print(f"[train] checkpoint -> {ckpt_path}", flush=True)

    print("[train] done.", flush=True)


if __name__ == "__main__":
    main()
