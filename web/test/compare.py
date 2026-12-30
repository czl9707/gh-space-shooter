"""Check a browser render against the same render by the installed package.

Usage: compare.py <request.json> <rendered-file>
"""

import io
import json
import random
import sys
from pathlib import Path

from PIL import Image, ImageChops

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from gh_space_shooter.animation_pipeline import encode_animation  # noqa: E402
from gh_space_shooter.game import ColumnStrategy, RandomStrategy, RowStrategy  # noqa: E402

STRATEGIES = {"column": ColumnStrategy, "random": RandomStrategy, "row": RowStrategy}


def frames(data: bytes):
    image = Image.open(io.BytesIO(data))
    for index in range(image.n_frames):
        image.seek(index)
        yield image.convert("RGB"), image.info.get("duration")


request = json.loads(Path(sys.argv[1]).read_text())
actual = Path(sys.argv[2]).read_bytes()
random.seed(request["seed"])
expected = encode_animation(
    request["data"],
    STRATEGIES[request["strategy"]](),
    f"output.{request['format']}",
    fps=25,
    watermark=True,
    max_frames=250,
)
if actual == expected:
    print("identical bytes")
elif request["format"] != "webp":
    sys.exit(f"bytes differ: {len(actual)} here, {len(expected)} expected")
else:
    # Lossless WebP can be packed in different ways, so compare the pictures.
    pairs = list(zip(frames(actual), frames(expected), strict=True))
    for index, ((ours, our_time), (theirs, their_time)) in enumerate(pairs):
        if our_time != their_time or ImageChops.difference(ours, theirs).getbbox():
            sys.exit(f"frame {index} differs")
    print(f"identical pixels in {len(pairs)} frames")
