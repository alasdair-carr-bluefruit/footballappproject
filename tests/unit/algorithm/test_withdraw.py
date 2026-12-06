"""Late withdrawal — remove one player from a (tinkered) plan with minimal change.

The contract the coach relies on: only the spots the withdrawn player held move
(plus, in goal, the keeper's own outfield spot; plus at most a few reported
evening-out swaps). Everything else in the plan is untouched.
"""

import random
from datetime import date

import pytest

from backend.algorithm.rotation_engine import generate_rotation
from backend.algorithm.withdraw import add_back_player, withdraw_player
from backend.models.game_config import get_config
from backend.models.match import Match, Squad
from backend.models.player import GKTier
from backend.models.rotation import Position
from tests.conftest import make_player

pytestmark = pytest.mark.unit


def _squad(n: int, specialist: bool = True) -> Squad:
    players = []
    if specialist:
        players.append(make_player("Keeper", GKTier.SPECIALIST))
    while len(players) < n:
        i = len(players) + 1
        players.append(make_player(f"P{i}", GKTier.CAN_PLAY if i % 3 == 0 else GKTier.EMERGENCY_ONLY,
                                   skill_rating=(i % 5) + 1))
    return Squad(players=players)


def _names(plan):
    return [{k.value: p.name for k, p in s.lineup.items()} for s in plan.slots]


def _run(plan, squad, match, who, share_gk=False):
    withdrawn = next(p for p in squad.available if p.name == who)
    remaining = [p for p in squad.available if p is not withdrawn]
    return withdrawn, remaining, withdraw_player(
        plan, withdrawn, remaining, match.game_config, equal_time=True, share_gk=share_gk,
    )


@pytest.mark.parametrize("size,formation,n", [(5, "1-2-1", 8), (7, "2-3-1", 10), (9, "3-3-2", 12)])
def test_only_withdrawn_players_spots_change(size, formation, n):
    match = Match(date=date(2026, 6, 1), game_config=get_config(size, formation))
    squad = _squad(n)
    plan = generate_rotation(squad, match)
    before = _names(plan)
    outfielder = next(p.name for p in plan.slots[0].outfield_players)

    withdrawn, remaining, res = _run(plan, squad, match, outfielder)
    after = _names(res.plan)

    assert all(withdrawn not in s.lineup.values() for s in res.plan.slots)
    # Every slot still has a full team.
    assert all(len(s.lineup) == size for s in res.plan.slots)
    # Cover changes happen exactly where the withdrawn player was.
    touched = {(c["slot_index"], c["position"]) for c in res.changes}
    for i, (b, a) in enumerate(zip(before, after)):
        for pos in b:
            if (i, pos) not in touched:
                assert a.get(pos) == b[pos], f"slot {i} {pos} moved without being reported"
    cover = [c for c in res.changes if c["reason"] in ("cover", "keeper") and c["player_out"] == outfielder]
    held = [(i, pos) for i, b in enumerate(before) for pos, name in b.items() if name == outfielder]
    assert {(c["slot_index"], c["position"]) for c in cover} == set(held)


def test_input_plan_is_not_modified():
    match = Match(date=date(2026, 6, 1), game_config=get_config(5, "1-2-1"))
    squad = _squad(8)
    plan = generate_rotation(squad, match)
    before = _names(plan)
    _run(plan, squad, match, "P2")
    assert _names(plan) == before


def test_time_stays_even_in_equal_mode():
    match = Match(date=date(2026, 6, 1), game_config=get_config(7, "2-3-1"))
    squad = _squad(10, specialist=False)
    plan = generate_rotation(squad, match)
    _, remaining, res = _run(plan, squad, match, "P4")
    counts = [res.plan.slot_count_for_player(p) for p in remaining]
    assert max(counts) - min(counts) <= 1
    assert sum(f["diff"] for f in res.fairness) == sum(
        1 for c in res.changes if c["reason"] == "cover" and c["player_in"]
    )


def test_withdrawn_keeper_replaced_by_one_keeper_per_period():
    match = Match(date=date(2026, 6, 1), game_config=get_config(5, "1-2-1"))
    squad = _squad(8, specialist=False)
    plan = generate_rotation(squad, match)
    keeper = plan.slots[0].gk.name

    _, _, res = _run(plan, squad, match, keeper)
    cfg = match.game_config
    for period in range(cfg.periods):
        idxs = [i for i in range(cfg.total_slots) if cfg.period_of(i) == period]
        gks = {res.plan.slots[i].gk.name for i in idxs}
        assert len(gks) == 1, f"keeper changes mid-period {period}: {gks}"
    assert any(c["reason"] == "keeper" for c in res.changes)


def _two_keeper_squad():
    random.seed(1234)
    match = Match(date=date(2026, 6, 1), game_config=get_config(5, "1-2-1"))
    players = [
        make_player("Gk1", GKTier.PREFERRED),
        make_player("Gk2", GKTier.CAN_PLAY),
        *[make_player(f"E{i}", GKTier.EMERGENCY_ONLY) for i in range(6)],
    ]
    squad = Squad(players=players)
    return match, squad, generate_rotation(squad, match)


def test_real_keeper_always_takes_goal_when_not_rotating():
    """"Rotate keeper?" off: Gk1 withdraws, Gk2 (who ticked GK) covers every
    goal period — nobody who didn't tick GK goes in, whatever the game time."""
    match, squad, plan = _two_keeper_squad()
    _, _, res = _run(plan, squad, match, "Gk1", share_gk=False)
    keepers = {c["player_in"] for c in res.changes if c["reason"] == "keeper"}
    assert keepers == {"Gk2"}
    assert all(s.gk.name == "Gk2" for s in res.plan.slots)


def test_rotating_keeper_keeps_time_fair():
    """"Rotate keeper?" on: Gk2 covers goal first, but isn't put in goal for the
    whole match — once that would push them past a fair share, another child
    covers the remaining period."""
    match, squad, plan = _two_keeper_squad()
    _, remaining, res = _run(plan, squad, match, "Gk1", share_gk=True)
    keepers = [c["player_in"] for c in res.changes if c["reason"] == "keeper"]
    assert keepers and keepers[0] == "Gk2"
    counts = [res.plan.slot_count_for_player(p) for p in remaining]
    assert max(counts) - min(counts) <= 2
    assert res.plan.slot_count_for_player(squad.available[1]) < len(plan.slots)


def test_squad_drops_below_full_team_plays_short_with_warning():
    match = Match(date=date(2026, 6, 1), game_config=get_config(5, "1-2-1"))
    squad = _squad(5, specialist=False)
    plan = generate_rotation(squad, match)
    _, _, res = _run(plan, squad, match, "P2")
    assert all(len(s.lineup) == 4 for s in res.plan.slots)
    assert any(w.startswith("Not enough players") for w in res.plan.warnings)


def test_tinkered_plan_kept_apart_from_holes():
    """A coach edit elsewhere in the plan survives the withdrawal untouched."""
    match = Match(date=date(2026, 6, 1), game_config=get_config(7, "2-3-1"))
    squad = _squad(10)
    plan = generate_rotation(squad, match)
    # "Tinker": swap two outfielders' positions in slot 3.
    s3 = plan.slots[3]
    (pa, a), (pb, b) = [(k, v) for k, v in s3.lineup.items() if k != Position.GK][:2]
    s3.lineup[pa], s3.lineup[pb] = b, a
    tinkered = _names(plan)[3]
    # Withdraw someone NOT in slot 3.
    victim = next(p.name for p in squad.available
                  if p.name != "Keeper" and p not in s3.lineup.values())
    _, _, res = _run(plan, squad, match, victim)
    if not any(c["slot_index"] == 3 for c in res.changes):
        assert _names(res.plan)[3] == tinkered


# ── Add back ──────────────────────────────────────────────────────────────────

def _add(plan, squad_after, match, who, share_gk=False, equal_time=True):
    r = next(p for p in squad_after if p.name == who)
    return add_back_player(
        plan, r, squad_after, match.game_config, equal_time=equal_time, share_gk=share_gk,
    )


@pytest.mark.parametrize("size,formation,n", [(5, "1-2-1", 8), (7, "2-3-1", 10), (9, "3-3-2", 12)])
def test_add_back_gives_fair_time_with_few_changes(size, formation, n):
    match = Match(date=date(2026, 6, 1), game_config=get_config(size, formation))
    squad = _squad(n)
    plan = generate_rotation(squad, match)
    victim = next(p.name for p in plan.slots[0].outfield_players)
    withdrawn, remaining, out = _run(plan, squad, match, victim)
    before = _names(out.plan)

    res = _add(out.plan, squad.available, match, victim)
    after = _names(res.plan)
    pool = [p for p in squad.available if p.gk_status != GKTier.SPECIALIST]
    counts = [res.plan.slot_count_for_player(p) for p in pool]
    assert max(counts) - min(counts) <= 1
    assert res.plan.slot_count_for_player(withdrawn) >= min(counts)
    # Only reported spots moved; every lineup still full and duplicate-free.
    touched = {(c["slot_index"], c["position"]) for c in res.changes}
    for i, (b, a) in enumerate(zip(before, after)):
        assert len(a) == size and len(set(a.values())) == size
        for pos, name in b.items():
            if (i, pos) not in touched:
                assert a[pos] == name
    # Roughly their share, not a reshuffle.
    assert len(res.changes) <= res.plan.slot_count_for_player(withdrawn) + 3


def test_add_back_fills_a_short_team_first():
    match = Match(date=date(2026, 6, 1), game_config=get_config(5, "1-2-1"))
    squad = _squad(5, specialist=False)
    plan = generate_rotation(squad, match)
    _, _, out = _run(plan, squad, match, "P2")
    assert all(len(s.lineup) == 4 for s in out.plan.slots)
    res = _add(out.plan, squad.available, match, "P2")
    assert all(len(s.lineup) == 5 for s in res.plan.slots)
    assert {c["reason"] for c in res.changes} == {"fill"}


def test_returning_real_keeper_takes_goal_back_when_not_rotating():
    match, squad, plan = _two_keeper_squad()
    _, _, out = _run(plan, squad, match, "Gk1")
    assert all(s.gk.name == "Gk2" for s in out.plan.slots)
    res = _add(out.plan, squad.available, match, "Gk1", share_gk=False)
    # Gk1 (preferred) only displaces a lesser keeper: Gk2 is can_play.
    assert all(s.gk.name == "Gk1" for s in res.plan.slots)
    cfg = match.game_config
    for i in range(1, cfg.total_slots):
        if not cfg.is_period_start(i):
            assert res.plan.slots[i].gk is res.plan.slots[i - 1].gk


def test_returning_specialist_gets_fair_goal_time_when_rotating():
    match = Match(date=date(2026, 6, 1), game_config=get_config(5, "1-2-1"))
    squad = _squad(10)  # "Keeper" is a specialist
    plan = generate_rotation(squad, match)
    _, _, out = _run(plan, squad, match, "Keeper")
    on = _add(out.plan, squad.available, match, "Keeper", share_gk=True)
    off = _add(out.plan, squad.available, match, "Keeper", share_gk=False)
    keeper = squad.available[0]
    assert all(s.gk is keeper for s in off.plan.slots)
    assert 0 < on.plan.slot_count_for_player(keeper) < len(plan.slots)
