"""Entry point of the browser runtime: turns a JSON request into an animation."""

import json
import random

from PIL import GifImagePlugin, Image, WebPImagePlugin

from gh_space_shooter.animation_pipeline import encode_animation
from gh_space_shooter.game import ColumnStrategy, RandomStrategy, RowStrategy
from gh_space_shooter.output import output_path_for_format

# Importing these two registers their formats. Pillow would otherwise look for
# every format it knows. The bundler drops imports that nothing mentions.
Image.plugins = (GifImagePlugin, WebPImagePlugin)
Image._initialized = 2

STRATEGIES = {
    "column": ColumnStrategy,
    "random": RandomStrategy,
    "row": RowStrategy,
}


def render_request(request: str) -> bytes:
    """Render ``{"data", "strategy", "format"}`` with the web app's fixed settings."""
    options = json.loads(request)
    if "seed" in options:  # Lets tests compare against the command line tool.
        random.seed(options["seed"])
    return encode_animation(
        data=options["data"],
        strategy=STRATEGIES[options["strategy"]](),
        output_path=output_path_for_format(options["format"]),
        fps=25,
        watermark=True,
        max_frames=250,
    )
