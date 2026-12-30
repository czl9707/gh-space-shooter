"""Reduce Pillow's built-in font to the glyphs that the watermark needs."""

import struct

# FreeType's hinter measures these letters to align all others.
HINTING_LETTERS = "THEZOCQSLUfijkdbhuvxznroescpqgjy0"
TABLES = (b"OS/2", b"cmap", b"glyf", b"head", b"hhea", b"hmtx", b"loca", b"maxp")


def subset(font: bytes, text: str) -> bytes:
    """Empty all glyphs that ``text`` does not use, and drop unread tables."""
    tables = read_tables(font)
    glyph_of = read_cmap(tables[b"cmap"])
    keep = {0} | {glyph_of[ord(char)] for char in text + HINTING_LETTERS}

    long_offsets = struct.unpack_from(">h", tables[b"head"], 50)[0]
    loca = tables[b"loca"]
    if long_offsets:
        offsets = struct.unpack(f">{len(loca) // 4}I", loca)
    else:
        offsets = [2 * item for item in struct.unpack(f">{len(loca) // 2}H", loca)]

    glyphs, new_offsets = b"", [0]
    for index, (start, end) in enumerate(zip(offsets, offsets[1:])):
        if index in keep:
            data = tables[b"glyf"][start:end]
            if data and struct.unpack_from(">h", data)[0] < 0:
                raise SystemExit(f"font.py cannot subset glyph {index}, made of other glyphs")
            glyphs += data
        new_offsets.append(len(glyphs))
    tables[b"glyf"] = glyphs
    if long_offsets:
        tables[b"loca"] = struct.pack(f">{len(new_offsets)}I", *new_offsets)
    else:
        halves = [item // 2 for item in new_offsets]
        tables[b"loca"] = struct.pack(f">{len(new_offsets)}H", *halves)
    return write_tables({tag: tables[tag] for tag in TABLES})


def read_tables(font: bytes) -> dict[bytes, bytes]:
    count = struct.unpack_from(">H", font, 4)[0]
    entries = (struct.unpack_from(">4sIII", font, 12 + 16 * i) for i in range(count))
    return {tag: font[offset : offset + size] for tag, _, offset, size in entries}


def write_tables(tables: dict[bytes, bytes]) -> bytes:
    directory, body = b"", b""
    start = 12 + 16 * len(tables)
    for tag, data in sorted(tables.items()):
        padded = data + bytes(-len(data) % 4)
        checksum = sum(struct.unpack(f">{len(padded) // 4}I", padded)) % 2**32
        directory += struct.pack(">4sIII", tag, checksum, start + len(body), len(data))
        body += padded
    return struct.pack(">IHHHH", 0x10000, len(tables), 0, 0, 0) + directory + body


def read_cmap(table: bytes) -> dict[int, int]:
    """Glyph numbers by character, from the common format 4 subtable."""
    for i in range(struct.unpack_from(">H", table, 2)[0]):
        start = struct.unpack_from(">I", table, 8 + 8 * i)[0]
        if struct.unpack_from(">H", table, start)[0] == 4:
            break
    else:
        raise SystemExit("font.py found no format 4 character map")
    size = struct.unpack_from(">H", table, start + 6)[0]
    ends = start + 14
    starts, deltas, ranges = ends + size + 2, ends + 2 * size + 2, ends + 3 * size + 2
    glyphs = {}
    for segment in range(0, size, 2):
        end, first, delta, offset = (
            struct.unpack_from(">H", table, base + segment)[0]
            for base in (ends, starts, deltas, ranges)
        )
        for char in range(first, end + 1):
            glyph = char
            if offset:
                position = ranges + segment + offset + 2 * (char - first)
                glyph = struct.unpack_from(">H", table, position)[0]
            glyphs[char] = (glyph + delta) & 0xFFFF if glyph or not offset else 0
    return glyphs
