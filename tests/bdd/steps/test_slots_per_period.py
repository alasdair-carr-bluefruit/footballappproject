"""Step definitions for slots_per_period.feature."""
from __future__ import annotations

from datetime import date

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from backend.algorithm.rotation_engine import generate_rotation
from backend.models.game_config import DEFAULT_FORMATIONS, season_config
from backend.models.match import Match, Squad
from backend.models.player import GKTier
from tests.conftest import make_player

pytestmark = pytest.mark.bdd

scenarios("slots_per_period.feature")


def _config(size: int, periods: int, spp: int, cap: int | None = None):
    length = 30 if periods == 2 else 10
    return season_config(
        size, DEFAULT_FORMATIONS[size], periods, length,
        slots_per_period=spp, mid_period_subs=cap,
    )


@given(parsers.parse("a {size:d}v{size2:d} match of {periods:d} periods split into {spp:d} slots each"),
       target_fixture="ctx")
def match_cfg(size, size2, periods, spp):
    return {"config": _config(size, periods, spp)}


@given(parsers.parse(
    "a {size:d}v{size2:d} match of {periods:d} periods split into {spp:d} slots each "
    "with a sub limit of {cap:d}"), target_fixture="ctx")
def match_cfg_cap(size, size2, periods, spp, cap):
    return {"config": _config(size, periods, spp, cap)}


@given(parsers.parse("a squad of {n:d} players {keeper}"))
def squad(ctx, n, keeper):
    players = []
    if keeper == "with a specialist keeper":
        players.append(make_player("Keeper", GKTier.SPECIALIST))
    else:
        players.append(make_player("Keeper", GKTier.PREFERRED))
    players.append(make_player("Backup", GKTier.CAN_PLAY))
    players += [make_player(f"P{i}", skill_rating=1 + i % 5) for i in range(3, n + 1)]
    ctx["squad"] = Squad(players=players)


@when("the rotation is generated")
def generate(ctx):
    cfg = ctx["config"]
    match = Match(date=date(2026, 12, 5), game_config=cfg, quarters=cfg.periods,
                  quarter_length_mins=cfg.period_length_mins, share_gk=True)
    ctx["plan"] = generate_rotation(ctx["squad"], match)


@then(parsers.parse("the plan has {total:d} slots"))
def total_slots(ctx, total):
    assert len(ctx["plan"].slots) == total
    assert [s.slot_index for s in ctx["plan"].slots] == list(range(total))


@then("the keeper only changes at period breaks")
def keeper_per_period(ctx):
    cfg, plan = ctx["config"], ctx["plan"]
    for s in range(1, len(plan.slots)):
        if not cfg.is_period_start(s):
            assert plan.slots[s].gk is plan.slots[s - 1].gk, f"keeper changed mid-period at slot {s}"
    assert all(slot.gk is not None for slot in plan.slots)


@then("every player's playing time is within 1 slot of the rest of the outfield squad")
def fair_time(ctx):
    plan = ctx["plan"]
    outfield = [p for p in ctx["squad"].players if p.gk_status != GKTier.SPECIALIST]
    counts = [plan.slot_count_for_player(p) for p in outfield]
    assert max(counts) - min(counts) <= 1, {p.name: plan.slot_count_for_player(p) for p in outfield}
    for slot in plan.slots:
        assert len(slot.players) == ctx["config"].players_per_slot


@then(parsers.parse("no mid-period sub point changes more than {cap:d} players"))
def sub_cap(ctx, cap):
    cfg, plan = ctx["config"], ctx["plan"]
    for s in range(1, len(plan.slots)):
        if cfg.is_period_start(s):
            continue
        before = {id(p) for p in plan.slots[s - 1].players}
        changes = sum(1 for p in plan.slots[s].players if id(p) not in before)
        assert changes <= cap, f"slot {s}: {changes} changes (cap {cap})"
