"""Enemy snapshots reuse the previous frame's records; they must equal a full rebuild."""

import itertools
from types import SimpleNamespace

import pytest

from gh_space_shooter.game.svg_timeline import EnemyFrameState, _enemy_states


def _full(healths):
    return tuple(
        EnemyFrameState(id=f"{x},0", x=x, y=0, health=health)
        for x, health in enumerate(healths)
        if health
    )


def _game(states):
    enemies = [SimpleNamespace(enemy_id=s.id, x=s.x, y=s.y, health=s.health) for s in states]
    return SimpleNamespace(enemies=enemies)


@pytest.mark.parametrize("before", list(itertools.product((1, 2), repeat=4)))
def test_any_combination_of_hits_matches_a_full_rebuild(before):
    """Includes one enemy being hit while another is destroyed in the same frame."""
    known = _full(before)
    previous = SimpleNamespace(enemies=known)
    for hits in itertools.product((0, 1), repeat=4):
        after = _full([health - hit for health, hit in zip(before, hits)])
        assert _enemy_states(_game(after), previous) == after
