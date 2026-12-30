"""Pack the Python code the browser needs, and nothing else, into one zip.

Usage: <host-python> bundle.py <work-dir> <output-zip>

Must run on the Python built by build.sh, because bytecode is version-specific.
"""

import binascii
import importlib
import re
import sys
import zipfile
from pathlib import Path
from types import CodeType

from font import subset
from shake import Shaker

WEB = Path(__file__).resolve().parent.parent
REPO = WEB.parent

# Where Python starts, and modules it loads by a name made up at run time.
ROOTS = [
    ("web_render", "render_request"),
    ("encodings", "search_function"),
    ("encodings.utf_8", "getregentry"),
]
# Names that code puts together at run time, which shake.py cannot see.
DYNAMIC_NAMES = {
    "gif_encoder",  # Image._getencoder
    "raw_encoder",
}
# Built into the interpreter, so they do not come from the zip.
FROZEN = {
    "abc", "codecs", "io", "_collections_abc", "_sitebuiltins", "genericpath",
    "ntpath", "posixpath", "os", "site", "stat", "importlib._bootstrap",
    "importlib._bootstrap_external", "zipimport",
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
    files |= python_files(work / "pillow", work / "pillow" / "PIL")
    files |= python_files(REPO / "src", REPO / "src" / "gh_space_shooter")
    files["web_render"] = WEB / "src" / "web_render.py"
    # Small replacements for standard modules that make no sense in a browser.
    files |= python_files(WEB / "src" / "stand_ins", WEB / "src" / "stand_ins")

    sources = {}
    for name, path in files.items():
        if name in FROZEN:
            continue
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


def load_c_modules(work: Path) -> dict[str, set[str]]:
    """The names in each C module that the browser's interpreter contains."""
    config = (work / "target" / "Modules" / "config.c").read_text()
    names = re.findall(r'^\s*\{"(\w+)", (?:PyInit_|_PyWarnings_Init|NULL)', config, re.MULTILINE)
    # posix has fewer functions in a browser than here, so leave it out.
    return {
        name: {item for item in dir(importlib.import_module(name)) if not item.startswith("__")}
        for name in names
        if name in sys.builtin_module_names and name != "posix"
    }


def shake(work: Path) -> Shaker:
    sources, packages = load_sources(work)
    shaker = Shaker(sources, packages, load_cuts(), load_c_modules(work))
    shaker.run(ROOTS, DYNAMIC_NAMES)
    return shaker


def without_line_numbers(code: CodeType) -> CodeType:
    constants = (
        without_line_numbers(item) if isinstance(item, CodeType) else item
        for item in code.co_consts
    )
    return code.replace(co_consts=tuple(constants), co_linetable=b"")


def main() -> None:
    work, target = (Path(argument).resolve() for argument in sys.argv[1:3])
    shaker = shake(work)
    # Entries are stored, not compressed: the finished file is compressed as a
    # whole for the download, which is smaller and quicker to import from.
    with zipfile.ZipFile(target, "w", zipfile.ZIP_STORED) as archive:
        for name in sorted(shaker.live_modules):
            path = name.replace(".", "/")
            path += "/__init__.pyc" if shaker.modules[name].is_package else ".pyc"
            code = compile(shaker.result(name), name, "exec", dont_inherit=True, optimize=2)
            data = importlib._bootstrap_external._code_to_hash_pyc(  # type: ignore[attr-defined]
                without_line_numbers(code), bytes(8), checked=False
            )
            archive.writestr(zipfile.ZipInfo(path), bytes(data))
    print(f"Kept {len(shaker.live_modules)} Python modules, {target.stat().st_size:,} bytes")
    if "--why" in sys.argv:
        for name, reason in sorted(shaker.reasons.items()):
            print(f"  {name} <- {reason}")
    print("Built in:", " ".join(sorted(shaker.missing)))


if __name__ == "__main__":
    main()
