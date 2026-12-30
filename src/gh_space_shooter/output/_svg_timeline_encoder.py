"""Timeline/object-based SVG encoder.

The encoder turns sampled frames back into the few formulas that produced them
and writes each formula as one SMIL animation:

* stars follow a closed ``animateMotion`` path at constant speed;
* bullets and large explosions share a small set of motion profiles, each
  triggered by a list of start times;
* small explosions are exact pixel paths, switched on and off;
* each enemy has one animation that sleeps until the first hit;
* the ship only stores where each move starts and ends.

Everything except the stars is chained to one clock animation (``m``) that
restarts itself, so an animation is only active while it has something to do.
Stars run on their own cycles and keep drifting when the game loops.
"""

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import groupby
import math
from operator import sub

from PIL import Image, ImageDraw, ImageFont

from ..constants import (
    BULLET_TRAIL_SPACING,
    BULLET_TRAILING_LENGTH,
    SHIP_POSITION_Y,
)
from ..game.render_context import RenderContext
from ..game.renderer import WATERMARK_TEXT
from ..game.svg_timeline import ExplosionFrameState, SvgTimelineFrame
from ._svg_entity_minifier import _tl_entity_minify
from ._svg_shared import _tl_hex, _tl_num, _to_compact_name
from ._svg_tracks import (
    _tl_discrete_key_times,
    _tl_linear_breakpoints,
    _tl_linear_key_times,
    _tl_pack_intervals,
    _tl_ship_breakpoints,
)


# Pillow truncates coordinates while browsers fill a pixel when its centre is
# covered. Moving fractional geometry back by just under half a pixel makes
# both pick the same pixels.
_FLOOR_SHIFT = -0.49
# Pillow truncates both edges of a star and of a bullet's glow, so these sit a
# little to either side of that. The values give the fewest differing pixels.
_STAR_SHIFT = -0.52
_BULLET_SHIFT = -0.45
# Row at which stars reappear after leaving the canvas.
_STAR_TOP = -2
# Breaks ties for geometry whose edges land exactly on a pixel centre.
_TIE_SHIFT = 0.01
# Constant-speed paths run this many frames early, so that a frame sampled at
# its exact start is already past any jump due on that frame.
_FRAME_LEAD = 0.004
# The same in pixels, for stars.
_STAR_LEAD = 0.03
# Explosion shapes are written this many times larger than drawn, which gives
# sub-pixel precision without decimal points.
_EXPLOSION_UNITS = 4

# Enemies hidden together, and shots per bullet path. Both trade a little markup
# for less work per repaint.
_ENEMY_WAVE_SIZE = 16
_SHOTS_PER_PATH = 16

# Reduces the travel that stands for waiting to a fraction of a pixel.
_TIME_SHRINK = 100000

# Passes of one star from which naming their common text pays off.
_MIN_SHARED_PASSES = 6

# Flashes are stacked in cells taller than the canvas, so that at most one shows.
_CELL = 250
_FLASHES_PER_PATH = 32
_FLASH_STEP = f"m0 {_CELL}h1m0 {_CELL}h"

_CLOCK = "m.begin"
# Chromium ignores animations of ``fill`` to ``none``.
_GONE = "#0000"


@dataclass
class _Flight:
    """One bullet: visible from frame ``start`` for ``len(ys)`` frames."""

    start: int
    x: float
    ys: list[float]


@dataclass
class _Blast:
    """One explosion: visible from frame ``start`` for ``len(progress)`` frames."""

    start: int
    state: ExplosionFrameState
    progress: list[float]


# (first frame, frame after the last, particle positions)
_Flash = tuple[int, int, list[tuple[int, int]]]


@dataclass
class _Timeline:
    """Per-object tracks gathered in a single pass over the frames."""

    ship_xs: list[float] = field(default_factory=list)
    flights: list[_Flight] = field(default_factory=list)
    blasts: list[_Blast] = field(default_factory=list)
    # Cell -> [(frame, health)], with health 0 meaning the enemy is gone.
    enemies: dict[tuple[int, int], list[tuple[int, int]]] = field(default_factory=dict)


def encode_svg_timeline_sequence(frames: list[SvgTimelineFrame], frame_duration: int) -> bytes:
    """Encode timeline snapshots into a compact animated SVG."""
    if not frames:
        return b""
    width, height = _tl_resolve_timeline_dimensions(frames)
    context = RenderContext.darkmode()
    timeline = _tl_collect_timeline(frames)
    count = len(frames)

    body: list[str] = [
        f'<rect width="{width}" height="{height}" fill="{_tl_hex(context.background_color)}">'
        f'<animate id="m" attributeName="x" begin="0;m.end" dur="{_tl_seconds(count, frame_duration)}"/>'
        "</rect>"
    ]
    # Fragments referred to from inside attribute values; unused ones are dropped.
    entities = {
        "n": f";{_CLOCK}+",
        "m": f"{_CLOCK}+",
        "w": "M0-99v-",
        "p": "v-.5V",
        "f": _FLASH_STEP,
        "z": _tl_enemy_outline(context),
    }
    body.extend(_tl_star_elements(frames, context, frame_duration, entities))
    body.extend(_tl_enemy_elements(timeline.enemies, context, count, frame_duration))
    body.extend(_tl_explosion_elements(timeline.blasts, context, count, frame_duration))
    body.extend(_tl_bullet_elements(timeline.flights, context, count, frame_duration))
    body.append(_tl_ship_element(timeline.ship_xs, context, frame_duration))

    markup = "".join(
        [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">',
            '<g shape-rendering="crispEdges">',
            *body,
            "</g>",
            _tl_watermark_element(width, height) if frames[0].watermark else "",
            "</svg>",
        ]
    )
    return _tl_entity_minify(markup, entities).encode("utf-8")


def _tl_resolve_timeline_dimensions(frames: list[SvgTimelineFrame]) -> tuple[int, int]:
    width = frames[0].width
    height = frames[0].height
    for frame in frames[1:]:
        if frame.width != width or frame.height != height:
            raise ValueError("All SVG timeline frames must have the same dimensions")
    return width, height


def _tl_collect_timeline(frames: list[SvgTimelineFrame]) -> _Timeline:
    timeline = _Timeline(ship_xs=[frame.ship_x for frame in frames])
    flights: dict[int, _Flight] = {}
    blasts: dict[int, _Blast] = {}
    healths: dict[tuple[int, int], int] = {}
    previous_enemies: object = None

    for index, frame in enumerate(frames):
        for bullet in frame.bullets:
            flight = flights.get(bullet.id)
            if flight is None:
                flights[bullet.id] = _Flight(index, bullet.x, [bullet.y])
            else:
                flight.ys.append(bullet.y)

        for explosion in frame.explosions:
            progress = _tl_explosion_progress(explosion)
            blast = blasts.get(explosion.id)
            if blast is None:
                blasts[explosion.id] = _Blast(index, explosion, [progress])
            else:
                blast.progress.append(progress)

        # Snapshots share the enemy tuple until something is hit.
        if frame.enemies is previous_enemies:
            continue
        previous_enemies = frame.enemies
        current = {(enemy.x, enemy.y): enemy.health for enemy in frame.enemies}
        changed = {cell for cell, _ in current.items() ^ healths.items()}
        for cell in changed:
            timeline.enemies.setdefault(cell, [] if index == 0 else [(0, 0)]).append(
                (index, current.get(cell, 0))
            )
        healths = current

    timeline.flights = list(flights.values())
    timeline.blasts = list(blasts.values())
    return timeline


def _tl_seconds(frame_count: float, frame_duration: int) -> str:
    return _tl_num(round(frame_count * frame_duration / 1000, 4))


def _tl_begin_list(starts: Iterable[int], frame_duration: int) -> str:
    text = ";".join(
        f"&m;{_tl_seconds(start, frame_duration)}" if start else _CLOCK for start in starts
    )
    return text.replace(";&m;", "&n;")


# Stars


def _tl_star_elements(
    frames: list[SvgTimelineFrame],
    context: RenderContext,
    frame_duration: int,
    entities: dict[str, str],
) -> list[str]:
    templates = frames[0].star_templates
    if any(not len(frame.star_xs) == len(frame.star_ys) == len(templates) for frame in frames):
        raise ValueError("SVG star position count changed between frames")

    shared: dict[str, str] = {}
    elements: list[str] = []
    columns = zip(*(frame.star_xs for frame in frames))
    rows = zip(*(frame.star_ys for frame in frames))
    for template, xs, ys in zip(templates, columns, rows):
        size = template.size
        level = max(0, min(255, int(255 * template.brightness)))
        fill = f'fill="{_tl_hex((level, level, level))}"'
        dot = f"h{size}v{size}h-{size}z"
        if xs.count(xs[0]) == len(xs) and ys.count(ys[0]) == len(ys):
            position = _tl_star_position(xs[0], ys[0], context)
            elements.append(f'<path d="M{position}{dot}" {fill}/>')
            continue
        # Dots are followed by another move in every shared path.
        reference = f"&o{size};"
        entities[reference[1:-1]] = f"{dot}m"
        cycle = _tl_star_cycle(xs, ys, context, frame_duration, reference, shared)
        if cycle:
            path, motion = cycle
        else:
            path = f"M0 0{dot}"
            motion = _tl_star_samples(xs, ys, context, frame_duration)
        elements.append(f'<path d="{path}" {fill}>{motion}</path>')
    if not elements:
        return []
    entities.update((reference[1:-1], text) for text, reference in shared.items())
    # Path coordinates start at the row where stars reappear. Dots waiting above
    # that row are covered with background.
    top = _tl_num(round(context.get_cell_position(0, _STAR_TOP)[1] + _STAR_SHIFT, 2))
    cover = f'fill="{_tl_hex(context.background_color)}"'
    return [
        f'<g transform="translate(0 {top})">{"".join(elements)}'
        f'<path d="M0-{top}H{frames[0].width}V0H0" {cover}/></g>'
    ]


def _tl_star_position(x: float, y: float, context: RenderContext) -> str:
    left, _ = context.get_cell_position(x, 0)
    height = (y - _STAR_TOP) * (context.cell_size + context.cell_spacing)
    return f"{math.floor(left)} {_tl_num(round(height, 2))}"


def _tl_star_cycle(
    xs: Sequence[float],
    ys: Sequence[float],
    context: RenderContext,
    frame_duration: int,
    dot: str,
    shared: dict[str, str],
) -> tuple[str, str] | None:
    """Describe a falling star as a tall column of dots that slides down once.

    Each pass has its own dot, one screen above the previous one, so only one
    dot is on the canvas at a time and the browser animates a single straight
    line. Following one path from pass to pass instead would make it measure
    the whole path on every update. Returns the shape and its motion, or None
    when the samples are not such a fall. ``shared`` maps text shared between
    shapes to its entity reference.
    """
    # The game holds its final state for a few frames. Stars drift through that
    # hold just as they drift across the loop.
    count = len(ys)
    while count > 1 and ys[count - 1] == ys[count - 2]:
        count -= 1
    xs, ys = xs[:count], ys[:count]
    # Stars reappear at exactly the top row. Built-ins scan the samples here,
    # since there are hundreds of thousands of them.
    wraps: list[int] = []
    for _ in range(ys[1:].count(_STAR_TOP)):
        wraps.append(ys.index(_STAR_TOP, wraps[-1] + 1 if wraps else 1))
    passes = [0, *wraps, count]
    moves = list(map(sub, ys[1:], ys))
    fall = max(moves, default=0.0)
    if fall <= 0:
        return None
    for start, end in zip(passes, passes[1:]):
        if fall - min(moves[start : end - 1], default=fall) > 1e-6:
            return None
        if xs[start:end].count(xs[start]) != end - start:
            return None

    step = context.cell_size + context.cell_spacing
    speed = fall * step
    y0 = (ys[0] - _STAR_TOP) * step
    bottom = (SHIP_POSITION_Y + 4 - _STAR_TOP) * step
    period = wraps[1] - wraps[0] if len(wraps) > 1 else math.floor(bottom / speed) + 1
    if (
        any(b - a != period for a, b in zip(wraps, wraps[1:]))
        or (wraps and count - wraps[-1] > period)
        or y0 < 0
    ):
        return None

    first_frames = wraps[0] if wraps else max(count, math.floor((bottom - y0) / speed) + 1)
    # Derive the speed from the rounded pass length so that every full pass
    # takes exactly ``period`` frames and errors do not accumulate.
    end = round(period * speed, 1)
    pace = end / period
    first_end = round(y0 + first_frames * pace, 1)
    # The first pass is joined midway. Being a hair ahead puts a star that is
    # sampled at its exact wrap frame back at the top.
    head_start = (first_end + _STAR_LEAD) / pace - first_frames

    columns = [math.floor(context.padding + xs[index] * step) for index in (0, *wraps)]
    offsets = [b - a for a, b in zip(columns, columns[1:])]
    path = f"M{columns[0]} 0{dot}"
    if offsets:
        path += f"{offsets[0]}{_tl_num(-first_end)}{dot}"
        # The text between two columns is the same for every pass.
        between = f"{_tl_num(-end)}{dot}"
        if len(offsets) >= _MIN_SHARED_PASSES:
            between = shared.setdefault(between, f"&s{_to_compact_name(len(shared))};")
        path += "".join(f"{offset}{between}" for offset in offsets[1:])
    # Whole seconds are short to write. They keep the star away for less than a
    # second before its cycle starts over.
    length = first_end + len(wraps) * end
    seconds = math.ceil(length / pace * frame_duration / 1000)
    distance = _tl_num(round(seconds * 1000 / frame_duration * pace, 2))
    return (
        f"{path}0 0",
        f'<animateMotion to="0,{distance}" '
        f'begin="{_tl_num(round(-head_start * frame_duration / 1000, 4))}" '
        f'dur="{seconds}" repeatCount="indefinite"/>',
    )


def _tl_star_samples(
    xs: Sequence[float], ys: Sequence[float], context: RenderContext, frame_duration: int
) -> str:
    """Fallback for stars that do not fall in a regular cycle."""
    count = len(ys)
    times: list[float] = []
    values: list[str] = []

    def add(time: float, sample: int) -> None:
        times.append(time)
        values.append(_tl_star_position(xs[sample], ys[sample], context))

    jumps = [
        index
        for index in range(1, count)
        if ys[index] < ys[index - 1] or xs[index] != xs[index - 1]
    ]
    for start, end in zip([0, *jumps], [*jumps, count]):
        for index in _tl_linear_breakpoints(ys[start:end]):
            add(start + index, start + index)
        add(end, end - 1)
    return (
        '<animateTransform attributeName="transform" type="translate" '
        f'values="{";".join(values)}" keyTimes="{_tl_linear_key_times(times, count)}" '
        f'begin="{_CLOCK}" dur="{_tl_seconds(count, frame_duration)}"/>'
    )


# Enemies


def _tl_enemy_outline(context: RenderContext) -> str:
    """Pillow's radius-2 corner is a single missing pixel; draw exactly that."""
    side = context.cell_size - 1
    return f"h{side}v1h1v{side}h-1v1h-{side}v-1h-1v-{side}h1z"


def _tl_enemy_elements(
    enemies: dict[tuple[int, int], list[tuple[int, int]]],
    context: RenderContext,
    frame_count: int,
    frame_duration: int,
) -> list[str]:
    """Draw one path per enemy, grouped by the order in which they disappear.

    Only active animations cost anything during playback. An enemy's animation
    sleeps until its first hit and ends when its whole wave is gone, from where
    a single animation keeps the wave hidden.
    """
    if not enemies:
        return []
    # Enemies inherit the most common colour.
    colors = Counter(_tl_enemy_color(track[0][1], context) for track in enemies.values())
    common = colors.most_common(1)[0][0]

    def path(cell: tuple[int, int], end: int) -> str:
        return _tl_enemy_path(
            cell, enemies[cell], context, end, frame_count, frame_duration, common
        )

    survivors = sorted(cell for cell, track in enemies.items() if track[-1][1])
    fallen = sorted(
        (cell for cell, track in enemies.items() if not track[-1][1]),
        key=lambda cell: (enemies[cell][-1][0], cell),
    )
    elements = [path(cell, frame_count) for cell in survivors]
    for offset in range(0, len(fallen), _ENEMY_WAVE_SIZE):
        wave = fallen[offset : offset + _ENEMY_WAVE_SIZE]
        cleared = enemies[wave[-1]][-1][0]
        elements.append(
            f'<g>{"".join(path(cell, cleared) for cell in wave)}'
            f'<set attributeName="display" to="none" '
            f'begin="{_tl_begin_list([cleared], frame_duration)}" end="m.end"/></g>'
        )
    return [f'<g fill="{common}">{"".join(elements)}</g>']


def _tl_enemy_color(health: int, context: RenderContext) -> str:
    if not health:
        return _GONE
    return _tl_hex(context.enemy_colors.get(health, context.enemy_colors[1]))


def _tl_enemy_path(
    cell: tuple[int, int],
    track: list[tuple[int, int]],
    context: RenderContext,
    end: int,
    frame_count: int,
    frame_duration: int,
    inherited: str,
) -> str:
    """One enemy, animated from its first hit until at least frame ``end``."""
    colors = [_tl_enemy_color(health, context) for _, health in track]
    steps = [(frame, color) for (frame, _), color in zip(track[1:], colors[1:]) if frame < end]
    x, y = context.get_cell_position(*cell)
    path = f'<path d="M{_tl_num(x + 1)} {_tl_num(y)}&z;"'
    if colors[0] != inherited:
        path += f' fill="{colors[0]}"'
    if not steps:
        return f"{path}/>"
    start = steps[0][0]

    # The animation may outlast the wave, which is hidden by then, but not the
    # loop. Whole seconds are short to write.
    spans = [float(end - start)]
    rounded = math.ceil((end - start) * frame_duration / 1000) * 1000 / frame_duration
    if start + rounded <= frame_count:
        spans.insert(0, rounded)
    choices = [
        (_tl_enemy_key_times(steps, span), _tl_seconds(span, frame_duration)) for span in spans
    ]
    key_times, duration = min(choices, key=lambda choice: sum(map(len, choice)))
    timing = f'begin="{_tl_begin_list([start], frame_duration)}" dur="{duration}"'
    if len(steps) == 1:
        return f'{path}><set attributeName="fill" to="{steps[0][1]}" {timing}/></path>'
    values = ";".join(color for _, color in steps)
    return (
        f'{path}><animate attributeName="fill" values="{values}" '
        f'keyTimes="{key_times}" calcMode="discrete" {timing}/></path>'
    )


def _tl_enemy_key_times(steps: list[tuple[int, str]], span: float) -> str:
    if len(steps) == 1:
        return ""
    return _tl_discrete_key_times([frame - steps[0][0] for frame, _ in steps], span)


def _tl_discrete_track(
    attribute: str,
    frames: Sequence[int],
    values: Sequence[str],
    frame_duration: int,
    earliest: Sequence[float] | None = None,
    kind: str = "",
) -> str:
    """Step through values, then hold the last one until the clock restarts.

    ``earliest`` widens the window in which a step may happen, for steps made
    while the object is hidden.
    """
    span = frames[-1]
    tag = "animateTransform" if kind else "animate"
    type_attr = f' type="{kind}"' if kind else ""
    return (
        f'<{tag} attributeName="{attribute}"{type_attr} values="{";".join(values)}" '
        f'keyTimes="{_tl_discrete_key_times(frames, span, earliest)}" calcMode="discrete" '
        f'begin="{_CLOCK}" dur="{_tl_seconds(span, frame_duration)}" fill="freeze"/>'
    )


# Explosions


def _tl_explosion_progress(explosion: ExplosionFrameState) -> float:
    if explosion.duration <= 0:
        return 1.0
    return min(1.0, max(0.0, explosion.elapsed_time / explosion.duration))


def _tl_explosion_stroke(progress: float, context: RenderContext) -> tuple[str, int]:
    alpha = int(255 * (1.0 - progress))
    size = int((1 - progress * 0.5) * 3) + 1
    return _tl_over_background(context.bullet_color, alpha, context), 2 * size + 1


def _tl_dots(points: Iterable[tuple[int, int]]) -> str:
    """Zero-length closed subpaths; the square line cap turns each into a dot."""
    parts: list[str] = []
    previous: tuple[int, int] | None = None
    for x, y in dict.fromkeys(points):
        if previous is None:
            command = "M"
        else:
            command = "m"
            x, y = x - previous[0], y - previous[1]
        parts.append(f"{command}{x}{'' if y < 0 else ' '}{y}z")
        previous = (x, y) if previous is None else (previous[0] + x, previous[1] + y)
    return "".join(parts)


def _tl_explosion_elements(
    blasts: list[_Blast], context: RenderContext, frame_count: int, frame_duration: int
) -> list[str]:
    profiles: dict[tuple[float, ...], list[_Blast]] = {}
    for blast in blasts:
        profiles.setdefault(tuple(round(p, 4) for p in blast.progress), []).append(blast)

    moving: list[str] = []
    phases: dict[float, list[_Flash]] = {}
    for profile, members in profiles.items():
        distinct = len(set(profile))
        dots = sum(len(blast.state.particle_angles) for blast in members)
        # Bytes: a moving slot has fixed markup, exact pixels cost per phase.
        if distinct > 1 and 450 + 85 * len(members) < 8 * dots * distinct:
            moving.extend(_tl_moving_blasts(profile, members, context, frame_count, frame_duration))
            continue
        for blast in members:
            _tl_add_exact_phases(blast, profile, context, phases)

    exact = [
        _tl_exact_blasts(progress, spans, context, frame_duration)
        for progress, spans in sorted(phases.items(), reverse=True)
    ]
    if not moving and not exact:
        return []
    # Destroying an enemy adds a short hit burst and then a long one on top of
    # it. Long bursts are the ones worth a moving slot.
    parts: list[str] = []
    if exact:
        parts.append(
            f'<g transform="matrix({1 / _TIME_SHRINK:g} 0 0 1 {_tl_num(_TIE_SHIFT)} '
            f'{_tl_num(_TIE_SHIFT)})">{"".join(exact)}</g>'
        )
    if moving:
        step = context.cell_size + context.cell_spacing
        origin = _tl_num(context.padding + context.cell_size // 2 + _TIE_SHIFT)
        parts.append(
            f'<g transform="matrix({step} 0 0 {step} {origin} {origin})">{"".join(moving)}</g>'
        )
    return [f'<g stroke-linecap="square">{"".join(parts)}</g>']


def _tl_blast_center(state: ExplosionFrameState, context: RenderContext) -> tuple[float, float]:
    x, y = context.get_cell_position(state.x, state.y)
    return x + context.cell_size // 2, y + context.cell_size // 2


def _tl_add_exact_phases(
    blast: _Blast,
    profile: tuple[float, ...],
    context: RenderContext,
    phases: dict[float, list[_Flash]],
) -> None:
    center_x, center_y = _tl_blast_center(blast.state, context)
    start = 0
    while start < len(profile):
        end = start + 1
        while end < len(profile) and profile[end] == profile[start]:
            end += 1
        distance = blast.progress[start] * blast.state.max_radius
        dots = [
            (
                int(center_x + distance * math.cos(angle)),
                int(center_y + distance * math.sin(angle)),
            )
            for angle in blast.state.particle_angles
        ]
        phases.setdefault(profile[start], []).append((blast.start + start, blast.start + end, dots))
        start = end


def _tl_upwards(dot: tuple[int, int]) -> tuple[int, int]:
    """Sort key under which every step upwards starts with a minus sign."""
    return -dot[1], dot[0]


def _tl_exact_blasts(
    progress: float,
    spans: list[_Flash],
    context: RenderContext,
    frame_duration: int,
) -> str:
    """Flash every explosion that shares one phase.

    All flashes are drawn in one static shape, stacked in cells above the
    canvas. A motion path steps through them: even cells are empty, odd ones
    hold a flash, and horizontal travel, shrunk to nothing by the surrounding
    group, stands for time. Each flash is thereby timed by a single number.
    """
    color, stroke_width = _tl_explosion_stroke(progress, context)
    active: dict[int, list[tuple[int, int]]] = {}
    for start, end, dots in spans:
        for frame in range(start, end):
            active.setdefault(frame, []).extend(dots)
    shows: list[_Flash] = []
    for frame in sorted(active):
        if shows and shows[-1][1:] == (frame, active[frame]):
            shows[-1] = (shows[-1][0], frame + 1, active[frame])
        else:
            shows.append((frame, frame + 1, active[frame]))

    elements: list[str] = []
    for index in range(0, len(shows), _FLASHES_PER_PATH):
        chunk = shows[index : index + _FLASHES_PER_PATH]
        first, last = chunk[0][0], chunk[-1][1]
        # Jump a little early so that no flash starts a frame late.
        path = [f"M0 {_CELL}h{_tl_num(chunk[0][1] - first - _FRAME_LEAD)}"]
        for (_, hidden, _), (start, end, _) in zip(chunk, chunk[1:]):
            path.append(f"m0 {_CELL}h{start - hidden}m0 {_CELL}h{end - start}")
        path.append(f"h{_tl_num(_FRAME_LEAD)}")
        shape = _tl_dots(
            (x, y - (2 * cell + 1) * _CELL)
            for cell, (_, _, dots) in enumerate(chunk)
            for x, y in sorted(dots, key=_tl_upwards)
        )
        elements.append(
            f'<g><animateMotion path="{"".join(path).replace(_FLASH_STEP, "&f;")}" '
            f'begin="{_tl_begin_list([first], frame_duration)}" '
            f'dur="{_tl_seconds(last - first, frame_duration)}"/>'
            f'<path d="{shape}" transform="scale({_TIME_SHRINK} 1)" '
            f'stroke="{color}" stroke-width="{stroke_width}"/></g>'
        )
    return "".join(elements)


def _tl_snapped_offset(center: float, offset: float, phases: Sequence[float]) -> int:
    """Whole-unit offset that lands on the right pixel in every phase if possible.

    Several offsets usually qualify. The roundest one keeps the differences
    between particles round as well, which compresses better.
    """
    shift = center + _TIE_SHIFT
    exact = offset * _EXPLOSION_UNITS
    targets = [
        (phase / _EXPLOSION_UNITS, math.floor(center + offset * phase) - shift)
        for phase in phases
        if phase > 0
    ]
    low = max((target / scale for scale, target in targets), default=exact)
    high = min(((target + 1) / scale for scale, target in targets), default=exact + 1)
    for multiple in (8, 4, 2, 1):
        for candidate in (round(exact / multiple) * multiple, math.ceil(low / multiple) * multiple):
            if low <= candidate < high:
                return candidate

    def misses(candidate: int) -> int:
        return sum(not target <= candidate * scale < target + 1 for scale, target in targets)

    return min(
        (math.floor(exact), math.ceil(exact)),
        key=lambda candidate: (misses(candidate), abs(candidate - exact)),
    )


def _tl_moving_blasts(
    profile: tuple[float, ...],
    members: list[_Blast],
    context: RenderContext,
    frame_count: int,
    frame_duration: int,
) -> list[str]:
    """Play one shared burst animation at every start time of a profile."""
    strokes = [_tl_explosion_stroke(progress, context) for progress in profile]
    length = len(profile)
    steps = [b - a for a, b in zip(profile, profile[1:]) if b > a]
    duration = _tl_seconds(length, frame_duration)

    phases_seen = sorted(set(profile))

    def shape(blast: _Blast) -> str:
        x, y = _tl_blast_center(blast.state, context)
        radius = blast.state.max_radius
        # Particles look alike, so any order will do; sorted ones compress better.
        return _tl_dots(
            sorted(
                (
                    _tl_snapped_offset(x, radius * math.cos(angle), phases_seen),
                    _tl_snapped_offset(y, radius * math.sin(angle), phases_seen),
                )
                for angle in blast.state.particle_angles
            )
        )

    step = context.cell_size + context.cell_spacing
    elements: list[str] = []
    for slot in _tl_pack_intervals(members, lambda blast: (blast.start, blast.start + length)):
        held = slot[-1].start + length >= frame_count
        last = profile[-1] if held else min(1.0, profile[-1] + steps[-1])
        scales = ";".join(_tl_num(round(p / _EXPLOSION_UNITS / step, 6)) for p in (*profile, last))
        begin = _tl_begin_list((blast.start for blast in slot), frame_duration)
        shapes = [shape(blast) for blast in slot]
        centers = [
            f"{_tl_num(round(blast.state.x, 3))} {_tl_num(round(blast.state.y, 3))}"
            for blast in slot
        ]
        if len(slot) == 1:
            base = f' d="{shapes[0]}" transform="translate({centers[0]})"'
            tracks = ""
        else:
            # Both are animated all the time, so static values would never show.
            base = ""
            frames = [0, *(blast.start for blast in slot[1:])]
            earliest = [0, *(blast.start + length for blast in slot[:-1])]
            tracks = _tl_discrete_track("d", frames, shapes, frame_duration, earliest)
            tracks += _tl_discrete_track(
                "transform", frames, centers, frame_duration, earliest, kind="translate"
            )
        timing = f'begin="{begin}" dur="{duration}"'
        # Even spacing would need no key times, but rounding in the browser can
        # then leave a frame's exact start one phase behind.
        phases = f'keyTimes="{_tl_discrete_key_times(range(length), length)}" calcMode="discrete"'
        elements.append(
            f'<path{base} vector-effect="non-scaling-stroke">{tracks}'
            f'<animateTransform attributeName="transform" type="scale" additive="sum" '
            f'values="{scales}" {timing}/>'
            f'<animate attributeName="stroke" values="{";".join(c for c, _ in strokes)}" '
            f'{phases} {timing}/>'
            f'<animate attributeName="stroke-width" values="{";".join(str(w) for _, w in strokes)}" '
            f'{phases} {timing}/></path>'
        )
    return elements


# Bullets


def _tl_bullet_symbol(context: RenderContext) -> str:
    """Bullet glow and trail, painted in the same order as the raster renderer.

    Every rectangle keeps its fractional offset so that it snaps to pixels on
    its own, as it does in Pillow.
    """
    step = context.cell_size + context.cell_spacing
    rects = [
        ((i + 1) * BULLET_TRAIL_SPACING * step, 0.0, (i + 1) / BULLET_TRAILING_LENGTH / 2)
        for i in range(BULLET_TRAILING_LENGTH)
    ]
    rects.extend((0.0, offset, fade) for offset, fade in ((0.6, 0.3), (0.4, 0.4), (0.2, 0.5), (0.0, 1.0)))
    parts: list[str] = []
    for center, offset, fade in rects:
        # Bullets are centred on whole pixels, so columns are known up front.
        left = math.floor(-0.5 - offset)
        right = math.floor(0.5 + offset)
        top = center - 4 - offset + _BULLET_SHIFT
        parts.append(
            f'<rect x="{left}" y="{_tl_num(round(top, 2))}" width="{right - left + 1}" '
            f'height="{_tl_num(round(9 + 2 * offset, 2))}" '
            f'fill="{_tl_over_background(context.bullet_color, int(fade * 255), context)}"/>'
        )
    return "".join(parts)


def _tl_bullet_elements(
    flights: list[_Flight], context: RenderContext, frame_count: int, frame_duration: int
) -> list[str]:
    """Fly bullets along constant-speed paths in which distance stands for time.

    Waiting between two shots is travel outside the canvas, so a slot needs no
    key times and only one animation however many bullets it carries. The group
    is scaled so that one unit is the distance covered in one frame, which
    makes nearly every coordinate a small integer.
    """
    step = context.cell_size + context.cell_spacing
    if not flights:
        return []
    speed = max(
        (a - b for flight in flights for a, b in zip(flight.ys, flight.ys[1:])), default=0.0
    )
    if speed <= 0:
        speed = 1.0
    origin = max(flight.ys[0] for flight in flights)

    elements: list[str] = []
    for slot in _tl_pack_intervals(
        flights, lambda flight: (flight.start, flight.start + len(flight.ys))
    ):
        starts = [0, *(flight.start for flight in slot[_SHOTS_PER_PATH::_SHOTS_PER_PATH])]
        motions: list[str] = []
        for index, (start, end) in enumerate(zip(starts, [*starts[1:], frame_count])):
            shots = [
                (
                    flight.start - start,
                    _tl_num(flight.x),
                    [round((origin - y) / speed, 3) for y in flight.ys],
                )
                for flight in slot[index * _SHOTS_PER_PATH : (index + 1) * _SHOTS_PER_PATH]
            ]
            path = _tl_flight_path(shots, end - start, end == frame_count)
            motions.append(
                f'<animateMotion path="{path}" begin="{_tl_begin_list([start], frame_duration)}" '
                f'dur="{_tl_seconds(end - start, frame_duration)}"/>'
            )
        elements.append(f'<use href="#b">{"".join(motions)}</use>')

    top = context.get_cell_position(0, origin)[1] + context.cell_size // 2
    scale = round(speed * step, 5)
    return [
        f'<g transform="matrix({step} 0 0 -{_tl_num(scale)} '
        f'{context.padding + context.cell_size // 2} {_tl_num(round(top, 4))})">'
        f'<defs><g id="b" transform="scale({_tl_num(1 / step)} -{_tl_num(1 / scale)})">{_tl_bullet_symbol(context)}'
        f'</g></defs>{"".join(elements)}</g>'
    ]


def _tl_flight_path(
    shots: list[tuple[int, str, list[float]]], length: int, at_loop_end: bool
) -> str:
    """Path lasting ``length`` frames; shots are (start frame, column, heights)."""
    path: list[str] = []
    travelled = 0.0

    def distance_to(frame: float) -> float:
        # Stay a little early so that jumps never happen a frame late.
        return round(max(0.0, frame - _FRAME_LEAD - travelled), 3)

    def wait(distance: float) -> None:
        nonlocal travelled
        if distance > 0:
            path.append(f"&w;{_tl_num(distance)}")
            travelled += distance

    for start, column, heights in shots:
        wait(distance_to(start))
        path.append(f"M{column} {_tl_num(heights[0])}")
        position = heights[0]
        last = len(heights) - 1
        held = at_loop_end and start + len(heights) >= length
        for index, height in enumerate(heights):
            if index < last and heights[index + 1] != height or index == last and not held:
                continue
            if position != height:
                path.append(f"V{_tl_num(height)}")
                travelled += abs(height - position)
                position = height
            following = heights[index + 2] if index + 2 <= last else None
            if height < following if following is not None else index < last and not held:
                # Falling back half a step costs a whole frame of travel by the
                # time the bullet moves on.
                path.append("v-.5")
                position = height - 0.5
                travelled += 0.5
            else:
                # Pauses that last longer return within each frame.
                path.append("v.5v-.5")
                travelled += 1
        if not held:
            rest = distance_to(start + len(heights))
            path.append(f"V{_tl_num(round(position + rest, 3))}")
            travelled += rest
    # The full length sets the pace, so close the path exactly.
    wait(round(length - travelled, 3))
    return "".join(path).replace("v-.5V", "&p;")


# Ship


def _tl_ship_element(xs: list[float], context: RenderContext, frame_duration: int) -> str:
    y = context.get_cell_position(0.0, SHIP_POSITION_Y)[1]
    shapes = _tl_ship_shapes(context)
    times, positions = _tl_ship_breakpoints(xs)
    left = context.get_cell_position(0, 0)[0] + context.cell_size // 2
    if len(set(positions)) == 1:
        x = left + positions[0] * (context.cell_size + context.cell_spacing)
        return f'<g transform="translate({_tl_num(round(x, 2))} {_tl_num(y)})">{shapes}</g>'

    motion = _tl_ship_motion(times, positions, len(xs), frame_duration)
    if motion:
        step = context.cell_size + context.cell_spacing
        return (
            f'<g transform="matrix({step} 0 0 {1 / _TIME_SHRINK:.0e} '
            f'{_tl_num(round(left + _FLOOR_SHIFT, 2))} {_tl_num(y)})">'
            f'<g transform="scale({_tl_num(1 / step)} {_TIME_SHRINK})">'
            f"{motion}{shapes}</g></g>"
        )
    centers = [
        _tl_num(round(left + x * (context.cell_size + context.cell_spacing), 2)) for x in positions
    ]
    return (
        f'<g transform="translate({_FLOOR_SHIFT} {_tl_num(y)})">{shapes}'
        f'<animateTransform attributeName="transform" type="translate" additive="sum" '
        f'values="{";".join(centers)}" keyTimes="{_tl_linear_key_times(times, times[-1])}" '
        f'begin="{_CLOCK}" dur="{_tl_seconds(times[-1], frame_duration)}" fill="freeze"/></g>'
    )


def _tl_ship_motion(
    times: list[float], positions: list[float], frame_count: int, frame_duration: int
) -> str:
    """One constant-speed path for the ship, or "" if its speed varies.

    Horizontal units are grid cells. While the ship waits the path runs
    vertically, which the surrounding group shrinks to nothing.
    """
    moves = [
        (t0, x0, x1, abs(x1 - x0) / (t1 - t0))
        for t0, t1, x0, x1 in zip(times, times[1:], positions, positions[1:])
        if x1 != x0
    ]
    speed = max(pace for _, _, _, pace in moves)
    if any(speed - pace > 1e-3 * speed for _, _, _, pace in moves):
        return ""
    x = round(positions[0], 2)
    path = [f"M{_tl_num(x)} 0"]
    travelled = 0.0

    def wait_until(time: float) -> None:
        nonlocal travelled
        wait = round(time * speed - travelled, 3)
        if wait > 0:
            path.append(f"v{_tl_num(wait)}")
            travelled += wait

    for start, _, target, _ in moves:
        wait_until(start)
        target = round(target, 2)
        path.append(f"H{_tl_num(target)}")
        travelled += abs(target - x)
        x = target
    # The full length sets the pace, so close the path exactly.
    path.append(f"v{_tl_num(max(0.001, round(frame_count * speed - travelled, 4)))}")
    return (
        f'<animateMotion path="{"".join(path)}" begin="{_CLOCK}" '
        f'dur="{_tl_seconds(frame_count, frame_duration)}"/>'
    )


@lru_cache(maxsize=1)
def _tl_ship_runs(height: int) -> dict[int, list[tuple[int, int, int, int]]]:
    """Rasterise the ship once with Pillow and return pixel rectangles by alpha."""
    wing_width = 8
    margin = 10
    image = Image.new("L", (2 * margin + 1, height + 2), 0)
    draw = ImageDraw.Draw(image)
    for alpha, side in ((128, -1), (128, 1)):
        draw.polygon(
            [
                (margin + side * 2, height * 0.5),
                (margin + side * wing_width, height * 0.8),
                (margin + side * wing_width, height),
                (margin + side * 2, height * 0.7),
            ],
            fill=alpha,
        )
        outer = margin + side * wing_width
        draw.rectangle(
            [min(outer, outer + side), height * 0.5, max(outer, outer + side), height], fill=255
        )
    draw.polygon(
        [(margin, 0), (margin - 3, height * 0.7), (margin, height), (margin + 3, height * 0.7)],
        fill=255,
    )

    rects: dict[int, list[tuple[int, int, int, int]]] = {}
    open_runs: dict[tuple[int, int, int], int] = {}
    for y in range(image.height):
        runs: set[tuple[int, int, int]] = set()
        if y < image.height - 1:
            x = 0
            for alpha, group in groupby(image.getpixel((px, y)) for px in range(image.width)):
                width = len(list(group))
                if alpha:
                    runs.add((int(alpha), x - margin, width))
                x += width
        for run in [run for run in open_runs if run not in runs]:
            top = open_runs.pop(run)
            rects.setdefault(run[0], []).append((run[1], top, run[2], y - top))
        for run in runs:
            open_runs.setdefault(run, y)
    return rects


def _tl_ship_shapes(context: RenderContext) -> str:
    parts: list[str] = []
    for alpha, rects in sorted(_tl_ship_runs(context.cell_size).items()):
        data = "".join(f"M{x} {y}h{w}v{h}h-{w}z" for x, y, w, h in sorted(rects))
        parts.append(
            f'<path d="{data}" fill="{_tl_over_background(context.ship_color, alpha, context)}"/>'
        )
    return "".join(parts)


@lru_cache(maxsize=256)
def _tl_composite(
    color: tuple[int, int, int], alpha: int, background: tuple[int, int, int]
) -> tuple[int, int, int]:
    base = Image.new("RGBA", (1, 1), (*background, 255))
    pixel = Image.alpha_composite(base, Image.new("RGBA", (1, 1), (*color, alpha))).getpixel((0, 0))
    assert isinstance(pixel, tuple)
    return pixel[0], pixel[1], pixel[2]


def _tl_over_background(color: tuple[int, int, int], alpha: int, context: RenderContext) -> str:
    """Opaque equivalent of a translucent colour.

    The raster renderer overwrites its overlay instead of blending into it, so
    translucent shapes only ever mix with the background.
    """
    return _tl_hex(_tl_composite(color, alpha, context.background_color))


def _tl_watermark_element(width: int, height: int) -> str:
    font = ImageFont.load_default()
    left, top, right, bottom = font.getbbox(WATERMARK_TEXT)
    x = width - (right - left) - 5 + left
    y = height - (bottom - top) - 5 + top
    return (
        f'<text x="{_tl_num(x)}" y="{_tl_num(y)}" dominant-baseline="text-before-edge" '
        f'font-family="Aileron, sans-serif" font-size="10px" fill="#646464" '
        f'fill-opacity="{_tl_num(128 / 255)}">{WATERMARK_TEXT}</text>'
    )
