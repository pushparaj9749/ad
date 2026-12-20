# ad — tiny diffusion models, from scratch

Two **class-conditional diffusion models** written from scratch in **JAX**
(≈3.8 M parameters each), trained on procedurally rendered synthetic data
with **x0-parameterization** (the network predicts the clean sample
directly, which keeps sampling stable without near-Bayes-optimal noise
estimates at high timesteps), conditioned via class one-hot + FiLM
embedding, sampled with classifier-free guidance.

| package | generates | classes | canvas |
|---|---|---|---|
| `videogen/` | short videos (GIF/MP4) | circle, square, triangle | 16 × 32×32 gray |
| `imggen/` | still images (PNG/GIF) | flower, smiley, heart, star | 32×32 RGB |

> This repo previously hosted the "ad." marketing site; it has been replaced
> by the models.

---

## videogen — video model

## How it works

| Stage | Details |
|---|---|
| **Data** | `videogen/data.py` renders clips on the fly (never stored): anti-aliased shape, constant velocity, elastic wall bounces, deterministic per `(class, seed)`. |
| **Model** | `videogen/model.py` — UNet over the clip stacked as 16 channels: base 32, multipliers (1, 2, 4) at 32/16/8, 2 res-blocks per level, GroupNorm + SiLU, zero-init last conv. Conditioning enters twice: class **one-hot appended to the input channels** (null class = zero channels) and a learned class embedding fused with the sinusoidal timestep embedding via FiLM. Cosine noise schedule, 1000 timesteps, x0-prediction target. |
| **Training** | `videogen/train.py` — Adam + warmup-cosine LR, global-norm clip, EMA 0.999, 10 % label dropout (for classifier-free guidance). Data rendered per step in NumPy. |
| **Sampling** | `videogen/sample.py` — DDIM (60 steps) with CFG scale 2.0, cond+uncond batched into one forward pass. Writes per-class grid `.gif` + `.mp4` and contact-sheet PNGs. |

## Install

```bash
pip install -r videogen/requirements.txt   # jax, optax, pillow, imageio, ...
```

## Train

```bash
python -m videogen.train --steps 6000 --out videogen/runs/main
# ~0.7 s/step on CPU; checkpoints to <out>/ckpt_latest.npz, config to config.json
# re-run with --resume to continue
```

## Sample

```bash
python -m videogen.sample --ckpt videogen/runs/main/ckpt_latest.npz \
                          --out videogen/samples --per-class 4 --cfg 2.0
```

Outputs (see `videogen/samples/`):

- `class{0,1,2}_{circle,square,triangle}.gif|.mp4` — 4 samples per class,
  side by side, animated
- `montage.png` — first frame of every sample
- `motion.png` — motion strip (frames 0/5/10/15) per class

## Results

Trained 6000 steps on CPU (≈70 min, 2 cores), final x0-MSE **0.031**:

| metric (EMA weights) | value |
|---|---|
| x0-MSE @ t=100 | 0.012 |
| x0-MSE @ t=500 | 0.018 |
| x0-MSE @ t=900 | 0.060 |
| x0-MSE @ t=999 | 0.232 (≈ prior floor — model has learned the data distribution) |
| class conditioning gap \|x0(y0)−x0(y1)\| @ t=900 | 0.016 (amplified ×2 by CFG at sampling) |

`samples/` holds the deliverables: per-class animated grids (`.gif` + `.mp4`,
4 samples each, 8 fps), a first-frame contact sheet (`montage.png`) and a
motion strip (`motion.png`, frames 0/5/10/15). Generated shapes are correct
per class — round circles, boxy squares, smaller triangles — moving across
frames on a clean black background.

> **Why x0-parameterization?** The initial eps-prediction run reconstructed
> well but could not *generate*: at t=999 the `1/sqrt(alpha_bar)` factor
> (≈629×) amplifies any noise-estimate error far beyond what a small
> training budget can afford, so the sampling chain never left pure noise.
> Predicting the clean clip directly makes the high-timestep target the
> bounded data prior itself — stable sampling, no blow-up.

## imggen — image model

Same recipe, still images: **flower / smiley / heart / star**, 32×32 RGB.

```bash
python -m imggen.train --steps 6000 --out imggen/runs/main   # ~0.7 s/step
python -m imggen.sample --ckpt imggen/runs/main/ckpt_latest.npz \
                        --out imggen/samples --per-class 4 --cfg 2.0
```

Outputs: `montage.png` (4×4 grid), `showcase.png` (one large sample per
class) and `denoise.gif` (the ancestral generation trajectory).

**Results** (6000 steps, final weighted x0-MSE **0.029**, ancestral
sampler): all four classes generate cleanly — pink flowers with gold
centres, classic yellow smiley faces with eyes and smiles, red hearts,
gold spiky stars — with per-class dark backgrounds, varied positions,
sizes and petal counts.

> **Two lessons from training this one:**
> 1. *Deterministic DDIM + MSE = posterior-mean mush.* Ancestral sampling
>    (fresh noise each step) is the default sampler here because it breaks
>    the averaging that otherwise keeps generated detail blurry.
> 2. *Random hues kill the bootstrap.* Averaging over full-circle colors
>    turns the high-timestep prior into gray mush the chain can never turn
>    back into a colored shape. Per-class fixed palettes (small jitter)
>    give the sampling chain a strong prototype ghost to start from —
>    this is what finally made all four classes generate.

---

## Layout

```
videogen/                   # video model
├── data.py                 # synthetic bouncing-shapes dataset
├── model.py                # UNet, schedule, embeddings, checkpoint I/O
├── train.py                # training loop (jit, EMA, resume)
├── sample.py               # DDIM + CFG sampling → GIF/MP4
├── requirements.txt
├── data_preview.png        # dataset contact sheet
├── runs/                   # checkpoints + config.json  (git-ignored)
└── samples/                # generated videos + contact sheets

imggen/                     # image model (shares videogen.model's UNet)
├── data.py                 # flower / smiley / heart / star renderer
├── model.py                # re-exports the shared UNet
├── train.py                # training loop (foreground-weighted x0 loss)
├── sample.py               # ancestral + CFG sampling → PNG/GIF
├── data_preview.png
├── runs/                   # (git-ignored)
└── samples/                # montage.png, showcase.png, denoise.gif
```
