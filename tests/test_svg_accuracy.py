"""Decode generated SVGs and compare every object with the source frames."""

import math
import re
import random

import pytest
from gh_space_shooter.game import ColumnStrategy, RandomStrategy, RowStrategy
from gh_space_shooter.game.animator import Animator
from gh_space_shooter.game.render_context import RenderContext
from gh_space_shooter.game.svg_timeline import (
    BulletFrameState,
    EnemyFrameState,
    StarTemplateState,
    SvgTimelineFrame,
)
from gh_space_shooter.output import SvgOutputProvider
from gh_space_shooter.output._svg_shared import _tl_hex

from smil import SVG, dots, motion_at, numbers, parse, value_at

CONTEXT = RenderContext.darkmode()
STEP = CONTEXT.cell_size + CONTEXT.cell_spacing
# Sampling a hair after the frame start avoids floating point ties only.
NUDGE = 1e-6


def _contributions(density: float) -> dict:
    rng = random.Random(5)
    return {
        "username": "test",
        "total_contributions": 0,
        "weeks": [
            {
                "days": [
                    {
                        "level": rng.randint(1, 4) if rng.random() < density else 0,
                        "date": "",
                        "count": 0,
                    }
                    for _ in range(7)
                ]
            }
            for _ in range(52)
        ],
    }


def _game(strategy, fps=40, density=0.15, max_frames=None):
    random.seed(11)
    animator = Animator(_contributions(density), strategy, fps=fps)
    provider = SvgOutputProvider()
    frames = list(provider.frame_stream(animator, max_frames))
    return frames, 1000 // fps


def _px(value: float) -> float:
    return CONTEXT.padding + value * STEP


class Decoded:
    def __init__(self, frames, duration):
        self.frames = frames
        self.duration = duration
        self.root = parse(SvgOutputProvider().encode(iter(frames), duration))
        self.loop = len(frames) * duration / 1000
        scene = self.root.find(f"{SVG}g")
        groups = scene.findall(f"{SVG}g")
        # Stars come first: pixel-sized squares relative to the top row.
        self.star_top = 0.0
        self.stars = []
        if frames[0].star_templates:
            star_group = groups.pop(0)
            self.star_top = numbers(star_group.get("transform"))[1] + 0.52
            self.stars = star_group.findall(f"{SVG}path")
        # Bullets fly in a group whose unit is the distance per frame, upwards.
        self.bullets, self.bullet_matrix = [], None
        for group in [group for group in groups if group.find(f"{SVG}use") is not None]:
            groups.remove(group)
            self.bullets = group.findall(f"{SVG}use")
            self.bullet_matrix = numbers(group.get("transform"))
        self.ship = groups.pop()
        # Longer bursts expand inside a group whose unit is a grid cell.
        self.explosions = [
            (numbers(cells.get("transform")), path)
            for g in groups
            if g.get("stroke-linecap")
            for cells in g.findall(f"{SVG}g")
            for path in cells.findall(f"{SVG}path")
        ]
        # Bursts lasting a frame: one group per shape, moved by its own path.
        self.flashes = [
            flash
            for g in groups
            if g.get("stroke-linecap")
            for flash in g.findall(f"{SVG}g/{SVG}g")
        ]
        # Enemies share a group, in which each wave has its own.
        self.enemies, self.enemy_fill = [], None
        for enemies in groups:
            if enemies.get("stroke-linecap"):
                continue
            self.enemy_fill = enemies.get("fill")
            self.enemies = [(None, path) for path in enemies.findall(f"{SVG}path")]
            self.enemies += [
                (wave, path)
                for wave in enemies.findall(f"{SVG}g")
                for path in wave.findall(f"{SVG}path")
            ]

    def time(self, index):
        return index * self.duration / 1000 + NUDGE

    def enemies_at(self, index):
        now = self.time(index)
        shown = {}
        for group, path in self.enemies:
            if group is not None and value_at(group, "display", now, self.loop) == "none":
                continue
            fill = value_at(path, "fill", now, self.loop) or self.enemy_fill
            if fill != "#0000":
                x, y = numbers(path.get("d"))[:2]
                shown[(x - 1, y)] = fill
        return shown

    def bullets_at(self, index):
        points = (motion_at(use, self.time(index), self.loop) for use in self.bullets)
        scale_x, _, _, scale_y, left, top = self.bullet_matrix or [0.0] * 6
        return sorted(
            (left + x * scale_x, top + y * scale_y) for x, y in filter(None, points) if y > -98
        )

    def explosions_at(self, index):
        """Active explosions as (centre or None, colour, width, dots)."""
        now = self.time(index)
        found = []
        for matrix, path in self.explosions:
            stroke = value_at(path, "stroke", now, self.loop)
            if not stroke:
                continue
            assert path.get("vector-effect") == "non-scaling-stroke"
            points = dots(value_at(path, "d", now, self.loop))
            width = int(value_at(path, "stroke-width", now, self.loop))
            center = value_at(path, "transform", now, self.loop, "translate")
            cx, cy = numbers(center or path.get("transform"))
            scale = float(value_at(path, "transform", now, self.loop, "scale"))
            unit, _, _, _, left, top = matrix
            for x, y in points:
                place = left + (cx + x * scale) * unit, top + (cy + y * scale) * unit
                found.append((stroke, width, *place, 1.1))
        height = float(self.root.get("height"))
        for flash in self.flashes:
            path = flash.find(f"{SVG}path")
            _, shift = motion_at(flash, now, self.loop) or (0.0, 0.0)
            found.extend(
                (path.get("stroke"), int(path.get("stroke-width")), x, y + shift, 0.0)
                for x, y in dots(path.get("d"))
                if -10 < y + shift < height + 10
            )
        return found


GAMES = {
    "column": lambda: _game(ColumnStrategy()),
    "row": lambda: _game(RowStrategy(), fps=25),
    "random": lambda: _game(RandomStrategy()),
    "busy": lambda: _game(RandomStrategy(), fps=20, density=0.6, max_frames=600),
    "cut": lambda: _game(RandomStrategy(), density=0.6, max_frames=137),
    "single frame": lambda: _game(ColumnStrategy(), max_frames=1),
    "no enemies": lambda: _game(ColumnStrategy(), density=0.0),
}


@pytest.fixture(scope="module", params=GAMES)
def game(request):
    return Decoded(*GAMES[request.param]())


def test_enemies_match_every_frame(game):
    for index, frame in enumerate(game.frames):
        expected = {
            (_px(enemy.x), _px(enemy.y)): _tl_hex(CONTEXT.enemy_colors[enemy.health])
            for enemy in frame.enemies
        }
        assert game.enemies_at(index) == expected, index


def test_bullets_match_every_frame(game):
    for index, frame in enumerate(game.frames):
        expected = sorted((_px(b.x) + 6, _px(b.y) + 6) for b in frame.bullets)
        actual = game.bullets_at(index)
        assert len(actual) == len(expected), index
        for (ax, ay), (ex, ey) in zip(actual, expected):
            assert ax == ex
            assert ay == pytest.approx(ey, abs=0.1), index


def test_ship_matches_every_frame(game):
    outer = numbers(game.ship.get("transform"))
    inner = game.ship.find(f"{SVG}g")
    for index, frame in enumerate(game.frames):
        if inner is None:
            x, y = outer
        else:
            position = motion_at(inner, game.time(index), game.loop)
            scale_x, _, _, scale_y, left, top = outer
            x = left + position[0] * scale_x + 0.49
            y = top + position[1] * scale_y
        assert x == pytest.approx(_px(frame.ship_x) + 6, abs=0.02), index
        assert y == pytest.approx(190, abs=0.1), index


def test_explosions_match_every_frame(game):
    for index, frame in enumerate(game.frames):
        actual = game.explosions_at(index)
        expected = []
        for explosion in frame.explosions:
            progress = explosion.elapsed_time / explosion.duration
            width = 2 * (int((1 - progress * 0.5) * 3) + 1) + 1
            for angle in explosion.particle_angles:
                distance = progress * explosion.max_radius
                expected.append(
                    (
                        width,
                        int(_px(explosion.x) + 6 + distance * math.cos(angle)),
                        int(_px(explosion.y) + 6 + distance * math.sin(angle)),
                    )
                )
        for width, ex, ey in expected:
            assert any(
                width == w and abs(x - ex) <= slack and abs(y - ey) <= slack
                for _, w, x, y, slack in actual
            ), (index, width, ex, ey, actual)
        for _, w, x, y, slack in actual:
            assert any(
                width == w and abs(x - ex) <= slack and abs(y - ey) <= slack
                for width, ex, ey in expected
            ), (index, w, x, y, expected)


def test_scaled_up_shapes_fit_the_bounds_of_every_browser(game):
    """Firefox and WebKit skip shapes whose bounds overflow 32 bits (1/60 and 1/64 px)."""
    # Leave room for displays and pages that enlarge the image.
    limit = 2**31 / 64 / 4
    width = float(game.root.get("width"))
    for element in game.root.iter():
        scale = re.fullmatch(r"scale\((\S+) (\S+)\)", element.get("transform", ""))
        if scale:
            scale_x, scale_y = map(float, scale.groups())
            assert scale_x * width < limit
            # Only the ship is scaled up vertically.
            assert scale_y * 20 < limit


def test_start_lists_fit_what_firefox_remembers():
    """Firefox keeps 100 start times per animation and drops the earliest."""
    game = Decoded(*_game(RandomStrategy(), density=0.95))
    longest = max(len(element.get("begin", "").split(";")) for element in game.root.iter())
    # Long enough to show that the limit was needed.
    assert 80 < longest <= 100


def test_bursts_never_scale_to_zero(game):
    """Firefox paints nothing at zero, not even strokes that keep their width."""
    for element in game.root.iter(f"{SVG}animateTransform"):
        if element.get("type") == "scale":
            assert min(map(float, element.get("values").split(";"))) > 0


def test_watermark_width_does_not_depend_on_the_font(game):
    for text in game.root.iter(f"{SVG}text"):
        right = float(text.get("x")) + float(text.get("textLength"))
        assert right <= float(game.root.get("width"))


def test_stars_match_until_the_final_hold(game):
    moving = len(game.frames)
    while moving > 1 and game.frames[moving - 1].star_ys == game.frames[moving - 2].star_ys:
        moving -= 1
    for index in range(0, moving, 3):
        frame = game.frames[index]
        for path, x, y in zip(game.stars, frame.star_xs, frame.star_ys, strict=True):
            # Stars of a single frame have no motion.
            left, top = motion_at(path, game.time(index), game.loop) or numbers(path.get("d"))[:2]
            assert left == math.floor(_px(x)), index
            assert game.star_top + top == pytest.approx(_px(y), abs=0.2), index


def test_stars_only_jump_while_below_the_canvas(game):
    """Columns and falls restart together, also when the whole cycle repeats."""
    height = float(game.root.get("height"))
    for path in game.stars:
        motions = path.findall(f"{SVG}animateMotion")
        if not motions:
            continue
        columns, fall = motions
        assert columns.get("begin") == fall.get("begin")
        passes = float(columns.get("dur")) / float(fall.get("dur"))
        assert passes == pytest.approx(len(columns.get("values").split(";")))
        restart = float(columns.get("dur")) + float(columns.get("begin"))
        _, before = motion_at(path, restart - 1e-6, game.loop)
        left, after = motion_at(path, restart + 1e-6, game.loop)
        assert game.star_top + before > height
        assert left == numbers(columns.get("values"))[0]
        assert abs(after) < 10


def _frame(index, **changes):
    values = dict(
        width=860,
        height=230,
        time_ms=index * 25,
        watermark=False,
        ship_x=0.0,
        enemies=(),
        bullets=(),
        explosions=(),
    )
    return SvgTimelineFrame(**{**values, **changes})


def test_irregular_star_falls_back_to_sampled_track():
    ys = [1.0, 1.5, 1.6, 3.0, 0.5, 0.9, 2.0]
    frames = [
        _frame(
            i,
            star_xs=(3.0 + (i > 3),),
            star_ys=(y,),
            star_templates=(StarTemplateState(1, 0.5),) if i == 0 else (),
        )
        for i, y in enumerate(ys)
    ]
    decoded = Decoded(frames, 25)
    for index, frame in enumerate(frames):
        text = value_at(decoded.stars[0], "transform", decoded.time(index), decoded.loop, "translate")
        x, y = numbers(text)
        assert (x, decoded.star_top + y) == pytest.approx((_px(frame.star_xs[0]), _px(frame.star_ys[0])), abs=0.2)


def test_paused_bullet_keeps_its_position():
    ys = [9.0, 8.5, 8.0, 8.0, 7.5, 7.5, 7.5, 7.0]
    frames = [_frame(i, bullets=(BulletFrameState(0, 4, y),)) for i, y in enumerate(ys)]
    frames += [_frame(len(ys)), _frame(len(ys) + 1, bullets=(BulletFrameState(1, 5, 9.0),))]
    test_bullets_match_every_frame(Decoded(frames, 25))


def test_ship_with_varying_speed_uses_key_times():
    positions = [5.0, 6.0, 7.0, 7.0, 7.5, 8.0, 8.0]
    decoded = Decoded([_frame(i, ship_x=x) for i, x in enumerate(positions)], 25)
    for index, x in enumerate(positions):
        shown = value_at(decoded.ship, "transform", decoded.time(index), decoded.loop, "translate")
        assert numbers(shown)[0] == pytest.approx(_px(x) + 6, abs=0.1)


def test_enemy_hit_on_last_frame():
    before = (EnemyFrameState("0:0", 0, 0, 2), EnemyFrameState("1:0", 1, 0, 1))
    frames = [
        _frame(0, enemies=before),
        _frame(1, enemies=before),
        _frame(2, enemies=(EnemyFrameState("0:0", 0, 0, 1),)),
    ]
    test_enemies_match_every_frame(Decoded(frames, 25))


def test_star_count_must_not_change():
    frames = [
        _frame(0, star_xs=(1,), star_ys=(1,), star_templates=(StarTemplateState(1, 1.0),)),
        _frame(1),
    ]
    with pytest.raises(ValueError, match="star position count"):
        SvgOutputProvider().encode(iter(frames), 25)
