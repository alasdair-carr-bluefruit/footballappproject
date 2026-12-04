"""Configurable slots per period (▶ item 11): GameConfig maths + config builders."""
import pytest

from backend.models.game_config import (
    MAX_SLOTS_PER_PERIOD,
    build_tournament_config,
    get_config,
    season_config,
)
from backend.models.match import Match

pytestmark = pytest.mark.unit


def test_default_is_two_slots_per_period():
    cfg = get_config(7, "2-3-1")
    assert cfg.slots_per_period == 2
    assert cfg.total_slots == 8


@pytest.mark.parametrize("spp,total", [(1, 4), (2, 8), (3, 12), (4, 16)])
def test_total_slots_scales_with_slots_per_period(spp, total):
    cfg = season_config(7, "2-3-1", 4, 12.5, slots_per_period=spp)
    assert cfg.slots_per_period == spp
    assert cfg.total_slots == total


@pytest.mark.parametrize("spp", [1, 2, 3, 4])
def test_period_of_and_period_start(spp):
    cfg = season_config(5, "1-2-1", 4, 10, slots_per_period=spp)
    for s in range(cfg.total_slots):
        assert cfg.period_of(s) == s // spp
        assert cfg.is_period_start(s) == (s % spp == 0)


def test_slot_minutes():
    assert season_config(9, "3-3-2", 2, 30, slots_per_period=3).slot_minutes == 10
    assert season_config(5, "1-2-1", 4, 10).slot_minutes == 5


def test_halves_honour_slots_per_period():
    cfg = season_config(7, "2-3-1", 2, 25, slots_per_period=3)
    assert cfg.periods == 2 and cfg.total_slots == 6 and cfg.period_label == "Half"


def test_season_sub_limit_override():
    assert season_config(7, "2-3-1", 4, 12.5).mid_period_subs == 3
    assert season_config(7, "2-3-1", 4, 12.5, mid_period_subs=1).mid_period_subs == 1
    assert season_config(9, "3-3-2", 4, 15, mid_period_subs=2).mid_period_subs == 2


def test_tournament_honours_slots_per_period():
    cfg = build_tournament_config(5, "1-2-1", 20, True, slots_per_period=3)
    assert cfg.periods == 2 and cfg.total_slots == 6
    cfg = build_tournament_config(5, "1-2-1", 20, False, slots_per_period=4)
    assert cfg.periods == 1 and cfg.total_slots == 4


@pytest.mark.parametrize("bad", [0, MAX_SLOTS_PER_PERIOD + 1])
def test_out_of_range_slots_per_period_rejected(bad):
    with pytest.raises(ValueError):
        season_config(5, "1-2-1", 4, 10, slots_per_period=bad)


def test_match_half_quarters_uses_config():
    from datetime import date
    cfg = season_config(5, "1-2-1", 4, 10, slots_per_period=3)
    assert Match(date=date(2026, 1, 1), game_config=cfg).half_quarters == 12
