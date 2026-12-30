"""XML entity minification helpers for SVG timelines."""

from collections import Counter
from collections.abc import Mapping
import itertools
import re

from ._svg_shared import _to_compact_name


_XML_ATTR_VALUE_RE = re.compile(r'="([^"]+)"')
_XML_PREDEFINED_ENTITIES = {"lt", "gt", "amp", "apos", "quot"}
_ENTITY_RE = re.compile(r"&(\w+);")


def _tl_entity_minify(svg_markup: str, entities: Mapping[str, str] | None = None) -> str:
    """Replace repeated attribute values with XML entities where that saves bytes.

    ``entities`` are names the markup already refers to; unused ones are dropped.
    """
    known = dict(entities or {})
    counts = Counter(_XML_ATTR_VALUE_RE.findall(svg_markup))
    repeated = sorted(
        ((value, count) for value, count in counts.items() if count > 1 and len(value) > 3),
        key=lambda item: (-item[1], item[0]),
    )

    used_names = _XML_PREDEFINED_ENTITIES | known.keys()
    selected: dict[str, str] = {}
    name_index = 0
    for value, count in repeated:
        name = _to_compact_name(name_index)
        while name in used_names:
            name_index += 1
            name = _to_compact_name(name_index)
        reference = f"&{name};"
        definition = f'<!ENTITY {name} "{value}">'
        if count * (len(value) - len(reference)) <= len(definition):
            continue
        selected[value] = reference
        name_index += 1

    minified = _XML_ATTR_VALUE_RE.sub(
        lambda match: f'="{selected.get(match.group(1), match.group(1))}"', svg_markup
    )
    definitions = "".join(
        f'<!ENTITY {reference[1:-1]} "{value}">' for value, reference in selected.items()
    )
    for name, value in reversed(known.items()):
        if f"&{name};" in minified or f"&{name};" in definitions:
            definitions = f'<!ENTITY {name} "{value}">{definitions}'
    if not definitions:
        return svg_markup

    # The most used entities get the shortest names.
    uses = Counter(_ENTITY_RE.findall(definitions + minified))
    names = (_to_compact_name(index) for index in itertools.count())
    renamed = {name: next(names) for name, _ in uses.most_common()}
    minified = _ENTITY_RE.sub(lambda match: f"&{renamed[match[1]]};", minified)
    definitions = _ENTITY_RE.sub(lambda match: f"&{renamed[match[1]]};", definitions)
    definitions = re.sub(
        r"<!ENTITY (\w+)", lambda match: f"<!ENTITY {renamed[match[1]]}", definitions
    )

    declaration = re.match(r"<\?xml[^>]+\?>", minified)
    split = declaration.end() if declaration else 0
    return f"{minified[:split]}<!DOCTYPE svg [{definitions}]>{minified[split:]}"
