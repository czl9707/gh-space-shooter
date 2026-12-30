"""Copy the C sources and adapt them for the browser runtime.

Usage: <python> prepare.py <pillow-source> <output>
"""

import re
import shutil
import sys
from pathlib import Path

# Pillow gives these functions fewer parameters than Python passes them. Native
# machines do not mind, but WebAssembly checks every call and would stop.
MISSING_ARGUMENT = {
    "_imaging.c": [
        "_isblock",
        "_getextrema",
        "_getprojection",
        "_split",
        "_getpalettemode",
        "_chop_invert",
        "ExportArrowSchemaPyCapsule",
        "ExportArrowArrayPyCapsule",
    ],
    "_imagingft.c": ["font_getvarnames", "font_getvaraxes"],
    "_webp.c": [
        "_anim_decoder_get_info",
        "_anim_decoder_get_next",
        "_anim_decoder_reset",
    ],
    "encode.c": ["_encode_to_pyfd"],
}


def add_missing_arguments(folder: Path) -> None:
    for name, functions in MISSING_ARGUMENT.items():
        path = folder / name
        text = path.read_text()
        for function in functions:
            text, count = re.subn(
                rf"^({function}\([^,()]+)\) \{{",
                r"\1, PyObject *Py_UNUSED(args)) {",
                text,
                flags=re.MULTILINE,
            )
            if count != 1:
                sys.exit(f"{name}: expected one definition of {function}, found {count}")
        path.write_text(text)


def main() -> None:
    pillow, output = map(Path, sys.argv[1:3])
    shutil.copytree(pillow / "src", output, dirs_exist_ok=True)
    add_missing_arguments(output)


if __name__ == "__main__":
    main()
