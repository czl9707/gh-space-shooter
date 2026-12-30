"""Pack the Python code the browser needs, and nothing else, into one file.

Usage: <host-python> bundle.py <work-dir> <output-dir> [--why]

Writes app.bin, which main.c reads, and names.txt for prepare.py. ``--why`` shows what needs each module.

Must run on the Python built by build.sh, because bytecode is version-specific.
"""

import binascii
import importlib
import marshal
import re
import struct
import sys
from pathlib import Path
from types import CodeType
from typing import Iterator

from font import subset
from shake import Shaker

WEB = Path(__file__).resolve().parent.parent
REPO = WEB.parent

# The start of importlib, which the interpreter holds itself.
IMPORTLIB = "_frozen_importlib"
# Where Python starts, and the functions that C code calls by name.
ROOTS = [
    ("web_render", "render_request"),
    (IMPORTLIB, "_install"),
    (IMPORTLIB, "_find_and_load"),
    (IMPORTLIB, "_handle_fromlist"),
    (IMPORTLIB, "_lock_unlock_module"),
]
# Names that code puts together at run time, which shake.py cannot see.
DYNAMIC_NAMES = {
    "gif_encoder",  # Image._getencoder
    "max_I",  # ImageMath
    "mul_I",
}
# C modules that starting the interpreter needs.
START_UP_MODULES = {
    "_imp", "_thread", "_warnings", "_weakref", "builtins", "marshal", "sys",
}  # fmt: skip
# C modules that the interpreter can contain. Any other import must be cut.
C_MODULES = START_UP_MODULES | {
    "_abc", "_bisect", "_collections", "_functools", "_heapq", "_io", "_json", "_operator",
    "_random", "_sre", "_struct", "_types", "array", "binascii", "itertools", "math",
}  # fmt: skip

# Changes that need to know what the web app does. Each text must occur once.
EDITS = {
    # Animations are only written, never opened, so the reading halves can go.
    "PIL.GifImagePlugin": [
        ("Image.register_open(GifImageFile.format, GifImageFile, _accept)\n", ""),
        ("Image.register_save(GifImageFile.format, _save)", 'Image.register_save("GIF", _save)'),
        ("Image.register_save_all(GifImageFile.format,", 'Image.register_save_all("GIF",'),
        ('Image.register_extension(GifImageFile.format, ".gif")\n', ""),
        ('Image.register_mime(GifImageFile.format, "image/gif")\n', ""),
    ],
    "PIL.Image": [
        # The older names of the constants, such as Image.BICUBIC.
        (
            "    for item in enum:\n        setattr(module, item.name, item.value)\n",
            "    pass\n",
        ),
        # Only RGB, RGBA and palette images exist here.
        ("if isinstance(lut, ImagePointHandler):", "if TYPE_CHECKING:"),
        ("elif fp == sys.stdout:", "elif TYPE_CHECKING:"),
        # Colours are numbers, not names.
        ("    if isinstance(color, str):", "    if TYPE_CHECKING:"),
        ("        if isinstance(im, str):", "        if TYPE_CHECKING:"),
        ('if "LAB" in (self.mode, mode):', "if TYPE_CHECKING:"),
    ],
    "PIL.ImageDraw": [
        ("                if isinstance(ink, str):", "                if TYPE_CHECKING:"),
        ("                if isinstance(fill, str):", "                if TYPE_CHECKING:"),
    ],
    "PIL.ImageMath": [
        (
            '    "int": imagemath_int,\n    "float": imagemath_float,\n'
            '    "equal": imagemath_equal,\n    "notequal": imagemath_notequal,\n'
            '    "min": imagemath_min,\n',
            "",
        ),
    ],
    # The C version replaces reduce() a few lines later.
    "functools": [
        (
            "reduce = _warn_python_reduce_kwargs(reduce)\ndel _warn_python_reduce_kwargs\n",
            "",
        ),
    ],
    "PIL.WebPImagePlugin": [
        ("Image.register_open(WebPImageFile.format, WebPImageFile, _accept)\n", ""),
        ("Image.register_save(WebPImageFile.format,", 'Image.register_save("WEBP",'),
        ("Image.register_save_all(WebPImageFile.format,", 'Image.register_save_all("WEBP",'),
        ('    Image.register_extension(WebPImageFile.format, ".webp")\n', ""),
        ('    Image.register_mime(WebPImageFile.format, "image/webp")\n', ""),
    ],
}
CUTS_FILE = Path(__file__).with_name("cuts.txt")


def load_cuts() -> dict[str, dict[str, str]]:
    """Read cuts.txt: ``[module]`` headings, then ``function`` or ``function: body`` lines."""
    cuts: dict[str, dict[str, str]] = {}
    for line in CUTS_FILE.read_text().splitlines():
        line = line.partition("#")[0].strip()
        if line.startswith("["):
            names = cuts.setdefault(line.strip("[]"), {})
        elif line:
            name, _, body = line.partition(":")
            names[name] = body.strip()
    return cuts


def python_files(root: Path, folder: Path) -> dict[str, Path]:
    """Map module names to source files for everything below ``folder``."""
    files = {}
    for path in sorted(folder.rglob("*.py")):
        parts = path.relative_to(root).with_suffix("").parts
        if parts[0] not in ("test", "idlelib", "site-packages"):
            files[".".join(parts).removesuffix(".__init__")] = path
    return files


def load_sources(work: Path) -> tuple[dict[str, str], set[str]]:
    (stdlib,) = work.glob("cpython-*/Lib")
    files = python_files(stdlib, stdlib)
    files[IMPORTLIB] = stdlib / "importlib" / "_bootstrap.py"
    (pillow,) = work.glob("pillow-*/src")
    files |= python_files(pillow, pillow / "PIL")
    files |= python_files(REPO / "src", REPO / "src" / "gh_space_shooter")
    files["web_render"] = WEB / "src" / "web_render.py"
    # Small replacements for standard modules that make no sense in a browser.
    files |= python_files(WEB / "src" / "stand_ins", WEB / "src" / "stand_ins")

    sources = {}
    for name, path in files.items():
        try:
            sources[name] = path.read_text("utf-8")
        except UnicodeDecodeError:
            continue  # An encoding test inside the standard library.
    for name, edits in EDITS.items():
        for old, new in edits:
            if sources[name].count(old) != 1:
                sys.exit(f"{name}: expected this text once: {old!r}")
            sources[name] = sources[name].replace(old, new)
    sources["PIL.ImageFont"] = shrink_font(
        sources["PIL.ImageFont"], sources["gh_space_shooter.game.renderer"]
    )
    packages = {name for name, path in files.items() if path.name == "__init__.py"}
    return sources, packages


def shrink_font(font_source: str, renderer_source: str) -> str:
    text = re.search(r'^WATERMARK_TEXT = "(.*)"$', renderer_source, re.MULTILINE)
    # load_default_imagefont() comes first and has a font of its own.
    start = font_source.index("def load_default(")
    data = re.search(r'base64\.b64decode\(\s*b"""(.*?)"""\s*\)', font_source[start:], re.DOTALL)
    if not (text and data):
        sys.exit("The watermark text or Pillow's built-in font has moved")
    small = subset(binascii.a2b_base64(data[1]), text[1])
    return font_source[: start + data.start()] + repr(small) + font_source[start + data.end() :]


def load_c_modules() -> dict[str, set[str]]:
    """The names in each C module that the browser's interpreter contains."""
    return {
        name: {item for item in dir(importlib.import_module(name)) if not item.startswith("__")}
        for name in C_MODULES
    }


def names_in(code: CodeType) -> set[str]:
    """Every name that running ``code`` could look up."""
    names = set(code.co_names) | set(code.co_varnames)
    for item in constants_in(code):
        if isinstance(item, CodeType):
            names |= names_in(item)
        elif isinstance(item, str):
            names |= set(re.findall(r"[A-Za-z_]\w*", item))
    return names


def constants_in(code: CodeType) -> Iterator[object]:
    stack = [*code.co_consts]
    while stack:
        item = stack.pop()
        yield item
        if isinstance(item, (tuple, frozenset)):
            stack.extend(item)


def shake(work: Path) -> Shaker:
    sources, packages = load_sources(work)
    shaker = Shaker(sources, packages, load_cuts(), load_c_modules())
    shaker.run(ROOTS, DYNAMIC_NAMES)
    return shaker


def without_line_numbers(code: CodeType) -> CodeType:
    constants = (
        without_line_numbers(item) if isinstance(item, CodeType) else item
        for item in code.co_consts
    )
    return code.replace(co_consts=tuple(constants), co_linetable=b"")


def write_names(target: Path, names: set[str], shaker: Shaker) -> None:
    """List the used names, and the C modules with an @ before them, for prepare.py."""
    modules = shaker.missing - {name for name in shaker.missing if name.startswith("PIL.")}
    if unknown := modules - C_MODULES:
        reasons = ", ".join(f"{name} (for {shaker.reasons[name]})" for name in sorted(unknown))
        sys.exit(f"Modules that are neither bundled nor built in: {reasons}")
    lines = sorted(names) + [f"@{name}" for name in sorted(modules | START_UP_MODULES)]
    target.write_text("\n".join(lines) + "\n")


def main() -> None:
    work, output = (Path(argument).resolve() for argument in sys.argv[1:3])
    shaker = shake(work)
    names = set(DYNAMIC_NAMES)
    modules = b""
    for name in sorted(shaker.live_modules):
        source = shaker.result(name)
        code = compile(source, name, "exec", dont_inherit=True, optimize=2)
        names |= names_in(code)
        data = marshal.dumps(without_line_numbers(code))
        size = -len(data) if shaker.modules[name].is_package else len(data)
        modules += name.encode() + b"\0" + struct.pack("<i", size) + data
    modules = struct.pack("<i", len(shaker.live_modules)) + modules
    (output / "app.bin").write_bytes(modules)
    write_names(output / "names.txt", names, shaker)
    print(f"Kept {len(shaker.live_modules)} Python modules, {len(modules):,} bytes")
    if "--why" in sys.argv:
        for name, reason in sorted(shaker.reasons.items()):
            print(f"  {name} <- {reason}")


if __name__ == "__main__":
    main()
