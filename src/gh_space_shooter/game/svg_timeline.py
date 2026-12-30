"""Timeline frame payloads for object-based SVG animation encoding."""

from dataclasses import dataclass
from operator import attrgetter, itemgetter
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from .game_state import GameState


_star_x = itemgetter("x")
_star_y = itemgetter("y")
_enemy_health = attrgetter("health")


class StarTemplateState(NamedTuple):
    size: int
    brightness: float


class EnemyFrameState(NamedTuple):
    id: str
    x: int
    y: int
    health: int


class BulletFrameState(NamedTuple):
    id: int
    x: int
    y: float


class ExplosionFrameState(NamedTuple):
    id: int
    x: float
    y: float
    elapsed_time: float
    duration: float
    max_radius: float
    particle_angles: tuple[float, ...]


@dataclass(frozen=True)
class SvgTimelineFrame:
    """A full game-state snapshot at a specific animation time."""

    width: int
    height: int
    time_ms: int
    watermark: bool
    ship_x: float
    enemies: tuple[EnemyFrameState, ...]
    bullets: tuple[BulletFrameState, ...]
    explosions: tuple[ExplosionFrameState, ...]
    star_templates: tuple[StarTemplateState, ...] = ()
    # One entry per star, in the order of ``star_templates``. Flat tuples keep a
    # long animation from allocating one object per star and frame.
    star_xs: tuple[float, ...] = ()
    star_ys: tuple[float, ...] = ()


def snapshot_svg_timeline_frame(
    game_state: "GameState",
    *,
    width: int,
    height: int,
    time_ms: int,
    watermark: bool,
    previous: SvgTimelineFrame | None = None,
) -> SvgTimelineFrame:
    """Build an immutable timeline snapshot from the current game state.

    Enemies only change when they are hit, so their tuple is shared with the
    ``previous`` snapshot whenever possible.
    """
    return SvgTimelineFrame(
        width=width,
        height=height,
        time_ms=time_ms,
        watermark=watermark,
        ship_x=game_state.ship.x,
        enemies=_enemy_states(game_state, previous),
        bullets=_bullet_states(game_state),
        explosions=_explosion_states(game_state),
        star_templates=_star_template_states(game_state) if time_ms == 0 else (),
        star_xs=tuple(map(_star_x, game_state.starfield.stars)),
        star_ys=tuple(map(_star_y, game_state.starfield.stars)),
    )


def _star_template_states(game_state: "GameState") -> tuple[StarTemplateState, ...]:
    return tuple(
        StarTemplateState(
            size=star["size"],
            brightness=star["brightness"],
        )
        for star in game_state.starfield.stars
    )


def _enemy_states(
    game_state: "GameState", previous: SvgTimelineFrame | None
) -> tuple[EnemyFrameState, ...]:
    # Enemies never move, keep their order, and only lose health or disappear.
    # Equal healths therefore mean an identical tuple, and after a hit every
    # other enemy can keep its previous state.
    known = previous.enemies if previous is not None else ()
    enemies = game_state.enemies
    current = list(map(_enemy_health, enemies))
    if current == list(map(_enemy_health, known)):
        return known
    if len(enemies) > len(known):
        return tuple(
            EnemyFrameState(id=enemy.enemy_id, x=enemy.x, y=enemy.y, health=enemy.health)
            for enemy in enemies
        )
    # Nearly always a single enemy was hit, so try to change only that one.
    index = 0
    for state, enemy in zip(known, enemies):
        if state.health != enemy.health or state.id != enemy.enemy_id:
            break
        index += 1
    gone = index == len(enemies) or known[index].id != enemies[index].enemy_id
    if len(enemies) == len(known) - gone:
        kept = () if gone else (known[index]._replace(health=current[index]),)
        states = known[:index] + kept + known[index + 1 :]
        if list(map(_enemy_health, states)) == current:
            return states
    healths = {enemy.enemy_id: enemy.health for enemy in enemies}
    return tuple(
        state if state.health == healths[state.id] else state._replace(health=healths[state.id])
        for state in known
        if state.id in healths
    )


def _bullet_states(game_state: "GameState") -> tuple[BulletFrameState, ...]:
    return tuple(
        BulletFrameState(
            id=bullet.bullet_id,
            x=bullet.x,
            y=bullet.y,
        )
        for bullet in game_state.bullets
    )


def _explosion_states(game_state: "GameState") -> tuple[ExplosionFrameState, ...]:
    return tuple(
        ExplosionFrameState(
            id=explosion.explosion_id,
            x=explosion.x,
            y=explosion.y,
            elapsed_time=explosion.elapsed_time,
            duration=explosion.duration,
            max_radius=explosion.max_radius,
            particle_angles=tuple(explosion.particle_angles),
        )
        for explosion in game_state.explosions
    )
