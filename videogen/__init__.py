"""videogen — a tiny class-conditional video diffusion model (DDPM) in JAX.

Pipeline: synthetic bouncing-shape clips -> UNet trained with a cosine
noise schedule -> DDIM + classifier-free-guidance sampling -> GIF/MP4.
"""

__version__ = "0.1.0"
