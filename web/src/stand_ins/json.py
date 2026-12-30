"""Stand-in for the standard module: the interpreter's C parser, set up directly.

It reads what JSON.stringify writes, so there is never space around the text.
"""

from _json import make_scanner


class _Options:
    strict = True
    object_hook = None
    object_pairs_hook = None
    array_hook = None
    parse_float = float
    parse_int = int
    parse_constant = float
    memo = {}


def loads(text):
    return make_scanner(_Options)(text, 0)[0]
