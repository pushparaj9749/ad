"""Class-conditional video diffusion model (DDPM, epsilon prediction) in JAX.

A clip of T grayscale frames is stacked into T channels and denoised in a
single UNet pass. Conditioning: sinusoidal timestep embedding + learned
class embedding, injected into every residual block via FiLM (scale/shift).
Classifier-free guidance is enabled by dropping the class label with
probability `p_uncond` during training (null class id = num_classes).

Also hosts the checkpoint helpers (npz + pickled pytree definition).
"""

from __future__ import annotations

import pickle
from pathlib import Path

import numpy as np
import jax
import jax.numpy as jnp

TIMESTEPS = 1000


# ---------------------------------------------------------------- schedule
def cosine_betas(timesteps: int = TIMESTEPS, s: float = 0.008) -> np.ndarray:
    steps = np.arange(timesteps + 1, dtype=np.float64)
    f = np.cos(((steps / timesteps) + s) / (1.0 + s) * np.pi / 2.0) ** 2
    alpha_bar = f / f[0]
    betas = 1.0 - alpha_bar[1:] / alpha_bar[:-1]
    return np.clip(betas, 0.0, 0.9999).astype(np.float32)


BETAS = cosine_betas()
ALPHAS_CUMPROD = np.cumprod(1.0 - BETAS).astype(np.float32)  # (TIMESTEPS,)


# ------------------------------------------------------------- embeddings
def timestep_embedding(t, dim: int):
    half = dim // 2
    freqs = jnp.exp(-jnp.log(10000.0) * jnp.arange(half, dtype=jnp.float32) / half)
    args = t.astype(jnp.float32)[:, None] * freqs[None]
    emb = jnp.concatenate([jnp.cos(args), jnp.sin(args)], axis=-1)
    if dim % 2:
        emb = jnp.pad(emb, ((0, 0), (0, 1)))
    return emb


# ----------------------------------------------------------------- layers
def _kaiming(key, shape):
    std = np.sqrt(2.0 / float(np.prod(shape[:-1])))
    return jax.random.normal(key, shape, jnp.float32) * std


def init_conv(key, cin: int, cout: int, k: int = 3):
    return {"w": _kaiming(key, (k, k, cin, cout)), "b": jnp.zeros((cout,), jnp.float32)}


def init_conv_zero(key, cin: int, cout: int, k: int = 3):
    del key
    return {"w": jnp.zeros((k, k, cin, cout), jnp.float32),
            "b": jnp.zeros((cout,), jnp.float32)}


def conv(p, x, s: int = 1):
    # data is NCHW; kernel stored as HWIO (k, k, cin, cout)
    out = jax.lax.conv_general_dilated(
        x, p["w"], (s, s), "SAME",
        dimension_numbers=("NCHW", "HWIO", "NCHW"))
    return out + p["b"][None, :, None, None]


def init_gn(c: int):
    return {"g": jnp.ones((c,), jnp.float32), "b": jnp.zeros((c,), jnp.float32)}


def group_norm(p, x, groups: int = 8):
    B, C, H, W = x.shape
    x = x.reshape(B, groups, C // groups, H, W)
    mean = x.mean(axis=(2, 3, 4), keepdims=True)
    var = x.var(axis=(2, 3, 4), keepdims=True)
    x = (x - mean) * jax.lax.rsqrt(var + 1e-5)
    x = x.reshape(B, C, H, W)
    return x * p["g"][None, :, None, None] + p["b"][None, :, None, None]


def init_resblock(key, cin: int, cout: int, emb_dim: int, groups: int = 8):
    k1, k2, k3, k4 = jax.random.split(key, 4)
    return {
        "gn1": init_gn(cin),
        "c1": init_conv(k1, cin, cout),
        "ew": _kaiming(k2, (emb_dim, 2 * cout)),
        "eb": jnp.zeros((2 * cout,), jnp.float32),
        "gn2": init_gn(cout),
        "c2": init_conv_zero(k3, cout, cout),   # zero-init: identity at start
        "skip": init_conv(k4, cin, cout, k=1) if cin != cout else None,
    }


def resblock(p, x, emb, groups: int = 8):
    h = group_norm(p["gn1"], x, groups)
    h = jax.nn.silu(h)
    h = conv(p["c1"], h)
    e = jax.nn.silu(emb) @ p["ew"] + p["eb"]
    scale, shift = jnp.split(e, 2, axis=-1)
    h = group_norm(p["gn2"], h, groups)
    h = h * (1.0 + scale[:, :, None, None]) + shift[:, :, None, None]
    h = jax.nn.silu(h)
    h = conv(p["c2"], h)
    return h + (conv(p["skip"], x) if p["skip"] is not None else x)


def init_emb(key, emb_dim: int, num_classes: int):
    k1, k2, k3 = jax.random.split(key, 3)
    return {
        "w1": _kaiming(k1, (emb_dim, emb_dim)),
        "b1": jnp.zeros((emb_dim,), jnp.float32),
        "w2": _kaiming(k2, (emb_dim, emb_dim)),
        "b2": jnp.zeros((emb_dim,), jnp.float32),
        "cls": jax.random.normal(k3, (num_classes + 1, emb_dim), jnp.float32) * 0.02,
    }


def embed(p, t, y):
    te = timestep_embedding(t, p["w1"].shape[0])
    h = jax.nn.silu(te @ p["w1"] + p["b1"]) @ p["w2"] + p["b2"]
    return h + p["cls"][y]


def upsample(x):
    return jnp.repeat(jnp.repeat(x, 2, axis=2), 2, axis=3)


# ------------------------------------------------------------------ UNet
def init_unet(key, *, in_ch: int, out_ch: int, base: int = 32,
              mults=(1, 2, 4), n_res: int = 2, emb_dim: int = 128,
              num_classes: int = 3, groups: int = 8):
    ks = jax.random.split(key, 64)
    idx = {"i": 0}

    def nk():
        i = idx["i"]
        idx["i"] += 1
        return ks[i]

    params = {"emb": init_emb(nk(), emb_dim, num_classes)}
    h_ch = base * mults[0]
    # class one-hot is concatenated to the video channels inside apply_unet
    params["conv_in"] = init_conv(nk(), in_ch + num_classes, h_ch)
    skips = [h_ch]

    down, down_ds = [], []
    for i, m in enumerate(mults):
        out = base * m
        level = []
        for _ in range(n_res):
            level.append(init_resblock(nk(), h_ch, out, emb_dim, groups))
            h_ch = out
            skips.append(h_ch)
        down.append(level)
        if i < len(mults) - 1:
            nd = base * mults[i + 1]
            down_ds.append(init_conv(nk(), h_ch, nd))
            h_ch = nd
            skips.append(h_ch)

    mid = [init_resblock(nk(), h_ch, h_ch, emb_dim, groups) for _ in range(2)]

    up = []
    for i in reversed(range(len(mults))):
        out = base * mults[i]
        level = []
        for _ in range(n_res + 1):
            in_ch = h_ch + skips.pop()
            level.append(init_resblock(nk(), in_ch, out, emb_dim, groups))
            h_ch = out
        up.append(level)

    params.update(down=down, down_ds=down_ds, mid=mid, up=up,
                  out_norm=init_gn(h_ch), out_conv=init_conv(nk(), h_ch, out_ch))
    return params


def apply_unet(params, x, t, y, groups: int = 8):
    """x (B, in_ch, H, W), t (B,) ints, y (B,) ints -> (B, out_ch, H, W).

    The class label enters twice: as a one-hot appended to the input
    channels (strong path; null class = all-zero channels) and as a
    learned embedding added to the timestep embedding (FiLM path).
    """
    num_classes = params["emb"]["cls"].shape[0] - 1
    oh = jax.nn.one_hot(y, num_classes, dtype=x.dtype)
    oh = jnp.broadcast_to(oh[:, :, None, None],
                          (x.shape[0], num_classes, x.shape[2], x.shape[3]))
    x = jnp.concatenate([x, oh], axis=1)
    emb = embed(params["emb"], t, y)
    h = conv(params["conv_in"], x)
    skips = [h]
    down = params["down"]
    for i, blocks in enumerate(down):
        for rb in blocks:
            h = resblock(rb, h, emb, groups)
            skips.append(h)
        if i < len(down) - 1:
            h = conv(params["down_ds"][i], h, s=2)
            skips.append(h)
    for rb in params["mid"]:
        h = resblock(rb, h, emb, groups)
    up = params["up"]
    for i, blocks in enumerate(up):
        for rb in blocks:
            h = jnp.concatenate([h, skips.pop()], axis=1)
            h = resblock(rb, h, emb, groups)
        if i < len(up) - 1:
            h = upsample(h)
    h = group_norm(params["out_norm"], h, groups)
    h = jax.nn.silu(h)
    return conv(params["out_conv"], h)


def num_params(params) -> int:
    return sum(int(np.prod(np.shape(l)))
               for l in jax.tree_util.tree_leaves(params))


# ------------------------------------------------------------- checkpoints
def save_ckpt(path, bundle) -> None:
    """bundle: any pytree (params, ema, opt_state, step, rng)."""
    leaves, treedef = jax.tree_util.tree_flatten(bundle)
    payload = {f"a{i}": np.asarray(l) for i, l in enumerate(leaves)}
    payload["treedef"] = np.frombuffer(pickle.dumps(treedef), dtype=np.uint8)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(path, **payload)


def load_ckpt(path):
    z = np.load(path)
    treedef = pickle.loads(z["treedef"].tobytes())
    leaves, i = [], 0
    while f"a{i}" in z:
        leaves.append(jnp.asarray(z[f"a{i}"]))
        i += 1
    return jax.tree_util.tree_unflatten(treedef, leaves)
