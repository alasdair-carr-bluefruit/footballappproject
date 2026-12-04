"""Regression: 9v9 halves on equal time must not leave a 2-slot playing-time gap.

Before 2026-12-04 the even-out-time pass only ran for non-default slots per
period, so a default 9v9 plan (2 halves × 2 slots) with 11–12 players and a
preferred keeper + can-play backup had a 2-slot spread in every plan: the
backup keeper's outfield chances got squeezed and someone else played extra.
The engine shuffles, so this measures a rate over seeds rather than one draw.
"""
import random
from datetime import date

import pytest

from backend.algorithm.rotation_engine import generate_rotation
from backend.models.game_config import season_config
from backend.models.match import Match, Squad
from backend.models.player import GKTier
from tests.conftest import make_player

pytestmark = pytest.mark.unit

_PICKS = [["DEF", "MID"], ["MID", "FWD"], [], ["DEF"], ["FWD", "MID", "DEF"], [], ["MID"]]
_SEEDS = range(20)


def _squad(n: int, seed: int) -> list:
    r = random.Random(seed * 97 + n)
    players = []
    for i in range(n):
        tier = GKTier.PREFERRED if i == 0 else GKTier.CAN_PLAY if i == 1 else GKTier.EMERGENCY_ONLY
        p = make_player(f"P{i}", tier, skill_rating=r.randint(1, 5))
        p.preferred_positions = [] if i < 2 else _PICKS[r.randrange(len(_PICKS))]
        players.append(p)
    return players


def _spread(n: int, seed: int, fairness: str, fairness_value: int, intensity: int) -> int:
    players = _squad(n, seed)
    random.seed(seed)
    match = Match(
        date=date(2026, 1, 1), game_config=season_config(9, "3-3-2", 2, 30), quarters=2,
        fairness=fairness, fairness_value=fairness_value,
        rotation_intensity=intensity, share_gk=True,
    )
    plan = generate_rotation(Squad(players=players), match)
    counts = [plan.slot_count_for_player(p) for p in players]
    return max(counts) - min(counts)


@pytest.mark.parametrize("n", [11, 12, 13])
@pytest.mark.parametrize("intensity", [0, 50, 100])
def test_9v9_equal_time_spread_is_at_most_one_slot(n, intensity):
    gaps = [s for s in _SEEDS if _spread(n, s, "equal", 0, intensity) > 1]
    # Was 100% (11–12 players) / ~70% (13) before the fix; now ~0–5%.
    assert len(gaps) <= len(_SEEDS) // 10, f"seeds with a >1-slot gap: {gaps}"
