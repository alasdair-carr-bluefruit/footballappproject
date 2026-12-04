"""Regression: a period-start slot must never field a short team.

Found 2026-12-04 while building slots-per-period: in competitive mode the
period-start selector could run out of players "with budget left" and leave a
slot one player down (e.g. 5v5 2-1-1, 6 players, fairness 60). The fix tops the
slot up with whoever has played least; it matters most at 1 slot per period,
where every slot is a period start.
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

_TIERS = [GKTier.SPECIALIST, GKTier.PREFERRED, GKTier.CAN_PLAY, GKTier.EMERGENCY_ONLY]
_PICKS = [["DEF", "MID"], ["MID", "FWD"], [], ["DEF"], ["FWD", "MID", "DEF"]]


def _squad(n: int, seed: int) -> list:
    random.seed(seed * 1000 + n)
    players = [
        make_player(
            f"P{i}",
            _TIERS[(i * seed + n) % 4] if i < 3 else GKTier.EMERGENCY_ONLY,
            skill_rating=1 + (i * 7 + seed) % 5,
        )
        for i in range(n)
    ]
    seen = False
    for p in players:
        if p.gk_status == GKTier.SPECIALIST:
            if seen:
                p.gk_status = GKTier.CAN_PLAY
            seen = True
    for i, p in enumerate(players):
        p.preferred_positions = _PICKS[(i + seed) % 5] if i >= 3 else []
    return players


@pytest.mark.parametrize("size,form,n,seed", [
    (5, "2-1-1", 6, 0),
    (6, "1-3-1", 7, 4),
    (9, "2-4-2", 11, 3),
])
@pytest.mark.parametrize("spp", [1, 2, 3])
def test_every_slot_is_a_full_team_in_competitive_mode(size, form, n, seed, spp):
    players = _squad(n, seed)
    cfg = season_config(size, form, 4, 10, slots_per_period=spp)
    random.seed(seed)
    match = Match(date=date(2026, 1, 1), game_config=cfg, quarters=4,
                  fairness="competitive", fairness_value=60, rotation_intensity=0, share_gk=False)
    plan = generate_rotation(Squad(players=players), match)
    for slot in plan.slots:
        assert len(slot.players) == cfg.players_per_slot, f"slot {slot.slot_index} short"
