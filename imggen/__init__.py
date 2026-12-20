"""imggen — a class-conditional image diffusion model (x0-pred DDPM) in JAX.

Generates 48x48 RGB images of one of four procedural classes:
flower / smiley / heart / star. Reuses the UNet from `videogen.model`;
only the dataset, training entry point and sampler live here.
"""

__version__ = "0.1.0"
