"""Copy the C sources and leave out what the browser cannot reach.

Usage: <python> prepare.py <work-dir> <output-dir> <bundle-dir> [--audit]

The linker removes functions that nothing refers to. Python reaches most C
functions through tables that map names to functions, though, and those keep
everything alive. names.txt, written by bundle.py, lists every name in the
bundled Python code. Without a table entry for a name that never occurs, the
linker can remove its function and everything only that function used.

With --audit, the tables stay complete and Python can still compile and profile
code, as audit.mjs needs.
"""

import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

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

# Special names that the interpreter itself relies on in its tables.
ALWAYS_USED = {
    "__bool__", "__call__", "__contains__", "__del__", "__delattr__", "__delitem__",
    "__dict__", "__dictoffset__", "__doc__", "__eq__", "__get__", "__getattr__",
    "__getattribute__", "__getitem__", "__hash__", "__init__", "__iter__", "__len__",
    "__module__", "__name__", "__ne__", "__new__", "__next__", "__qualname__", "__repr__",
    "__set__", "__setattr__", "__setitem__", "__str__", "__vectorcalloffset__",
    "__weaklistoffset__", "__weakref__",
}  # fmt: skip

# The pixel formats of all images that the renderer, and Pillow on its behalf,
# makes: colours, masks, palettes, and the sums of ImageMath. The second list has
# the formats of bytes that Pillow reads or writes for them.
IMAGE_MODES = {"1", "L", "P", "I", "RGB", "RGBA"}
RAW_MODES = {"L", "P", "RGB", "RGB_L", "RGBA", "RGBA_L"}

TABLE = re.compile(
    r"^[\w \t]*\b(?:PyMethodDef|PyGetSetDef|PyMemberDef|pytype_slotdef)\s+\w+\s*\[\w*\]\s*=\s*\{",
    re.MULTILINE,
)
# Clinic puts most table entries into macros of their own.
ENTRY_MACRO = re.compile(
    r'^(#\s*define \w+_(?:METHODDEF|GETSETDEF)\b)[ \t]*(?:\\\n\s*)?\{"(\w+)",.*\},?$', re.MULTILINE
)
ENTRY_NAME = re.compile(r'\s*(?:\{\s*"(\w+)"|\w*SLOT\w*\(\s*(\w+)\s*,)')
# Names that C code looks up in Python objects by itself.
C_LOOKUP = re.compile(
    r"_Py_ID\((\w+)\)"
    r'|(?:AttrString|CallMethod|GetOptionalAttrString|HasAttrString)\([^"\n;]*"(\w+)"'
)


def write(path: Path, text: str) -> None:
    """Write a file if it changed, so make rebuilds only what it must."""
    if not path.exists() or path.read_text("utf-8", "surrogateescape") != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8", "surrogateescape")


def split_entries(body: str) -> list[str]:
    """Split the inside of a C table at its commas, including the comma."""
    entries, start, depth, i = [], 0, 0, 0
    while i < len(body):
        char = body[i]
        if char in "\"'":
            i += 1
            while body[i] != char:
                i += 2 if body[i] == "\\" else 1
        elif body.startswith("/*", i):
            i = body.index("*/", i) + 1
        elif body.startswith("//", i):
            i = body.index("\n", i) - 1
        elif char in "{(":
            depth += 1
        elif char in "})":
            depth -= 1
        elif char == "," and not depth:
            entries.append(body[start : i + 1])
            start = i + 1
        i += 1
    return [*entries, body[start:]]


def prune_tables(text: str, names: set[str]) -> str:
    text = ENTRY_MACRO.sub(lambda m: m[0] if m[2] in names else m[1], text)
    result, position = [], 0
    for match in TABLE.finditer(text):
        if match.start() < position:
            continue
        end = text.index("\n}", match.end()) + 1
        kept = []
        for entry in split_entries(text[match.end() : end]):
            # Preprocessor lines, comments and macros can come before an entry.
            start = re.search(r"^[ \t]*(?:\{|\w*SLOT\w*\()", entry, re.MULTILINE)
            name = ENTRY_NAME.match(entry, start.start()) if start else None
            if name and (name[1] or name[2]) not in names:
                kept.append(entry[: start.start()])
            else:
                kept.append(entry)
        result += [text[position : match.end()], *kept]
        position = end
    return "".join([*result, text[position:]])


def prune_modes(text: str) -> str:
    """Drop the rows for other pixel formats from Pillow's conversion tables."""

    def row(match: re.Match) -> str:
        modes = set(re.findall(r"\bIMAGING_MODE_(\w+)", match[0]))
        raw_modes = set(re.findall(r"\bIMAGING_RAWMODE_(\w+)", match[0]))
        return match[0] if modes <= IMAGE_MODES and raw_modes <= RAW_MODES else ""

    return re.sub(r"^    \{IMAGING_MODE_\w+,\s*IMAGING_[^}]*\},?.*\n", row, text, flags=re.M)


def drop_collector_hooks(text: str) -> str:
    """Remove the functions that types have only for the garbage collector.

    Code can also call a type's clear function to free an object, so those stay
    in files that do.
    """
    hooks = "tp_traverse" if "->tp_clear(" in text else "tp_traverse|tp_clear"
    text = re.sub(rf"^\s*\{{Py_(?:{hooks}),[^}}]*\}},?\n", "", text, flags=re.M)
    text = re.sub(rf"^\s*\.(?:{hooks}) = [^,]*,\n", "", text, flags=re.M)
    text = re.sub(rf"^(\s*)[^\s,][^,\n]*,(\s*/\*\s*(?:{hooks})\s*\*/)", r"\1 0,\2", text, flags=re.M)
    text = re.sub(r"^(    PyDoc_STR\([^\n]*\), )(?:EXCSTORE ## _|\w+_)traverse,", r"\1NULL,", text, flags=re.M)
    # A type must normally have one of them.
    text = text.replace("&& type->tp_traverse == NULL)", "&& 0)")
    return re.sub(rf"^(\s*type->(?:{hooks}) = )\w+;", r"\1 NULL;", text, flags=re.M)


def drop_file_types(text: str) -> str:
    """Leave only BytesIO, and the classes it is based on, in the _io module."""
    keep = {"IOBase", "BufferedIOBase", "RawIOBase", "TextIOBase", "BytesIO", "BytesIOBuffer"}
    return re.sub(
        r"^    ADD_TYPE\(m, state->Py(\w+)_Type,[^;]*;\n",
        lambda m: m[0] if m[1] in keep else "",
        text,
        flags=re.MULTILINE,
    )


def load_cuts(audit: bool) -> dict[str, dict[str, str]]:
    """Read c-cuts.txt: ``[file]`` headings, then ``function`` or ``function: body``."""
    cuts: dict[str, dict[str, str]] = {}
    for line in (HERE / "c-cuts.txt").read_text().splitlines():
        line = "" if line.startswith("#") else line.strip()
        if line.startswith("["):
            functions = cuts.setdefault(line.strip("[]"), {})
        elif line and not (audit and line[0] == "!"):
            name, _, body = line.lstrip("!").partition(":")
            functions[name] = body.strip() or "__builtin_trap();"
    return cuts


def cut_functions(text: str, cuts: dict[str, str], file: str) -> str:
    if "*" in cuts:
        return cuts["*"].replace("\\n", "\n") + "\n"
    for name, body in cuts.items():
        if name.endswith("[]"):
            text, count = re.subn(
                rf"^([\w \t]*\b{name[:-2]}\s*(?:\[\w*\])?\s*= \{{).*?^\}};",
                r"\1 0 };",
                text,
                flags=re.MULTILINE | re.DOTALL,
            )
            if count != 1:
                sys.exit(f"{file}: expected one table {name}, found {count}")
            continue
        # Clinic can leave a comment before the body.
        pattern = re.compile(
            rf"^[ ]*(?:\w[\w \t*()]*[ *])?{name}\([^;{{}}]*?\)\s*(?:/\*[^/]*\*/\s*)?\{{", re.MULTILINE
        )
        matches = list(pattern.finditer(text))
        if not matches:
            sys.exit(f"{file}: no function named {name}")
        for match in reversed(matches):
            # The closing brace is as far in as an opening brace on its own line.
            indent = re.search(r"\n([ ]*)\{$|$", match[0])[1] or ""
            end = text.index(f"\n{indent}}}", match.end())
            text = f"{text[: match.end()]} {body} {text[end:]}"
    return text


def add_missing_arguments(text: str, functions: list[str], file: str) -> str:
    for function in functions:
        text, count = re.subn(
            rf"^({function}\([^,()]+)\) \{{",
            r"\1, PyObject *Py_UNUSED(args)) {",
            text,
            flags=re.MULTILINE,
        )
        if count != 1:
            sys.exit(f"{file}: expected one definition of {function}, found {count}")
    return text


def drop_frozen_modules(text: str) -> str:
    """Empty the lists in frozen.c. app.bin has all modules, in a smaller form."""
    text = re.sub(r'^#include "frozen_modules/.*"\n', "", text, flags=re.MULTILINE)
    for table in ("bootstrap_modules", "stdlib_modules", "test_modules"):
        start = text.index("{", text.index(f"_frozen {table}[]")) + 1
        end = text.index("{0, 0, 0}", start)
        text = f"{text[:start]}\n    {text[end:]}"
    return text


def drop_initial_state(text: str) -> str:
    """Drop a second copy of the interpreter's state, for starting it once more."""
    text = re.sub(r"^static const _PyRuntimeState initial = .*\n", "", text, flags=re.M)
    return re.sub(r"memcpy\([^;]*&initial[^;]*;", "__builtin_trap();", text)


def shrink_unicode_tables(database: str) -> str:
    """Keep the properties of the first 256 characters only.

    Names on GitHub are ASCII, and so is the text in the code that gets changed
    or examined. Any other character counts as one without properties.
    """

    def table(name: str) -> re.Match:
        return re.search(rf"\b{name}\[\] = \{{\n(.*?)\n\}};", database, re.DOTALL)

    shift = int(re.search(r"#define SHIFT (\d+)", database)[1])
    blocks = [int(item) for item in table("index1")[1].replace(",", " ").split()][: 256 >> shift]
    records = [int(item) for item in table("index2")[1].replace(",", " ").split()]
    records = records[: (max(blocks) + 1) << shift]
    kinds = table("_PyUnicode_TypeRecords")[1].splitlines()[: max(records) + 1]
    for name, rows in [
        ("index1", ", ".join(map(str, blocks))),
        ("index2", ", ".join(map(str, records))),
        ("_PyUnicode_TypeRecords", "\n".join(kinds)),
    ]:
        match = table(name)
        database = f"{database[: match.start(1)]}{rows}{database[match.end(1) :]}"
    return database


def main() -> None:
    work, output, bundle = map(Path, sys.argv[1:4])
    audit = "--audit" in sys.argv
    (pillow,) = work.glob("pillow-*/src")
    (cpython,) = work.glob("cpython-*/")
    (freetype,) = work.glob("freetype-*/")
    (webp,) = work.glob("libwebp-*/")

    texts: dict[Path, str] = {}
    sources = {"pillow": pillow, "python": cpython, "freetype": freetype, "webp": webp}
    for name, source in sources.items():
        target = output / name
        for path in source.rglob("*"):
            relative = path.relative_to(source)
            if path.is_dir() or relative.parts[0] == "Doc" or relative.parts[:2] == ("Lib", "test"):
                continue
            if path.suffix in (".c", ".h") and relative.parts[0] != "Lib":
                texts[target / relative] = path.read_text("utf-8", "surrogateescape")
            elif not (target / relative).exists():
                (target / relative).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target / relative)

    def edit(file: str, change, *arguments) -> None:
        texts[output / file] = change(texts[output / file], *arguments)

    for file, functions in MISSING_ARGUMENT.items():
        edit(f"pillow/{file}", add_missing_arguments, functions, file)
    for file, functions in load_cuts(audit).items():
        edit(file, cut_functions, functions, file)
    edit("python/Python/frozen.c", drop_frozen_modules)
    edit("python/Python/pystate.c", drop_initial_state)
    edit("python/Objects/unicodetype_db.h", shrink_unicode_tables)
    edit("python/Objects/unicodectype.c", str.replace, "code >= 0x110000", "code >= 256")
    edit("python/Modules/_io/_iomodule.c", drop_file_types)

    if not audit:
        lines = (bundle / "names.txt").read_text().split()
        names = {line for line in lines if line[0] != "@"} | ALWAYS_USED
        for path, text in texts.items():
            folder = path.relative_to(output).parts[1]
            if path.suffix == ".c" and "_test" not in str(path) and folder != "Programs":
                names |= {a or b for a, b in C_LOOKUP.findall(text)}

        def drop_lines(text: str, pattern: str) -> str:
            return re.sub(pattern, lambda m: m[0] if m[1] in names else "", text, flags=re.M)

        edit("python/Python/bltinmodule.c", drop_lines, r'^    SETBUILTIN\("(\w+)",.*\n')
        edit("python/Python/sysmodule.c", drop_lines, r'^    SET_SYS\w*\("(\w+)",[^;]*;\n')
        # These copy the functions that the pruned table may no longer have.
        edit("python/Python/sysmodule.c", drop_lines, r'^    COPY_SYS_ATTR\("\w+", "(\w+)"\);\n')
        edit("python/Python/sysmodule.c", drop_lines, r'^    COPY_SYS_ATTR\("(\w+)", "\w+"\);\n')
        # Each of these lines adds a type. Two types need another one to work.
        for name, helper in [("groupby", "_grouper"), ("tee", "teedataobject")]:
            if name in names:
                names.add(helper)
        for pattern in [
            r"^    ADD_TYPE\(mod, .*&(\w+)_spec\);\n",
            r"^    Py_SET_TYPE\(state->(\w+)_type, .*\n",
        ]:
            edit("python/Modules/itertoolsmodule.c", drop_lines, pattern)
        edit("pillow/_imagingmath.c", drop_lines, r'^    install_\w+\(d, "(\w+)", \w+\);\n')
        for file in ("Convert.c", "Pack.c", "Unpack.c"):
            edit(f"pillow/libImaging/{file}", prune_modes)
        for path, text in texts.items():
            if path.relative_to(output).parts[0] in ("pillow", "python"):
                texts[path] = drop_collector_hooks(prune_tables(text, names))

    for path, text in texts.items():
        write(path, text)


if __name__ == "__main__":
    main()
