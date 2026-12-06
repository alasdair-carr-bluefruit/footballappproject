"""Late withdrawal: take one player out of a plan, changing as little as possible.

The coach built and tinkered the plan the night before; on the morning a child
calls in sick. Regenerating would throw the tinkering away, so this is a REPAIR,
not a re-plan: every spot the withdrawn player held is filled, and every other
assignment stays exactly where the coach left it.

How each hole is filled:

* **In goal** — the keeper can't change mid-period, so one replacement keeper is
  chosen per period: the best keeper tier (with "Rotate keeper?" on, only among
  those it won't push past a fair share of the match), then someone already on
  the bench (one change) over someone moved back from outfield (whose spot then
  needs filling too), then whoever has played least.
* **Outfield** — a player on the bench in that slot comes on in that position:
  whoever has played least first (the withdrawn player's time is shared out),
  then not pushing a mid-period change over the sub limit, then someone who
  picked that position, then the fewest extra subs (so the same child covers a
  whole run rather than two children swapping in and out).
* **Evening out** — in equal-time plans, if filling the holes left the game-time
  gap wider than it was (and over 1 slot), a few extra one-for-one bench swaps
  close it. Each is reported as a change, so the coach sees everything.

If nobody is left on the bench for a slot, the team plays one short there and a
warning says so (only happens when the squad drops below a full team). When the
squad drops to exactly a full team, a resting specialist keeper goes back in goal
so nobody plays short.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from backend.algorithm.validator import soft_warnings, validate
from backend.models.game_config import GameConfig
from backend.models.player import GKTier, Player
from backend.models.rotation import (
    Position,
    RotationPlan,
    SlotAssignment,
    picks_allow,
    position_mode,
)

_KEEPER_TIER = {
    GKTier.SPECIALIST: 0,
    GKTier.PREFERRED: 0,
    GKTier.CAN_PLAY: 1,
    GKTier.EMERGENCY_ONLY: 2,
}

# Safety cap on the evening-out pass (each step is one extra change for the coach).
_MAX_BALANCE_SWAPS = 6


@dataclass
class WithdrawResult:
    plan: RotationPlan
    # One entry per position whose occupant changed:
    # {slot_index, position, player_out, player_in, reason, from_position}
    # reason: "cover" (took the withdrawn player's spot), "keeper" (went in goal),
    # "balance" (extra swap to keep game time even). player_in None = played short.
    changes: list[dict] = field(default_factory=list)
    # {player, before, after, diff} for every remaining player whose time changed.
    fairness: list[dict] = field(default_factory=list)


def withdraw_player(
    plan: RotationPlan,
    withdrawn: Player,
    players: list[Player],
    config: GameConfig,
    *,
    fairness_value: int = 0,
    equal_time: bool = True,
    share_gk: bool = False,
    granular: bool = False,
    prior_slots: dict | None = None,
    previous_match_zero_slot_players: set | None = None,
) -> WithdrawResult:
    """Remove ``withdrawn`` from every slot of ``plan`` with minimal disruption.

    ``players`` is the squad that is still available (``withdrawn`` excluded).
    ``prior_slots`` (tournament) adds earlier matches' time to the "who has
    played least" ordering. The input plan is not modified.
    """
    with position_mode(granular):
        return _withdraw(
            plan, withdrawn, players, config,
            fairness_value=fairness_value, equal_time=equal_time,
            share_gk=share_gk, prior_slots=prior_slots or {},
            must_play=previous_match_zero_slot_players,
        )


def _withdraw(
    plan: RotationPlan,
    withdrawn: Player,
    players: list[Player],
    config: GameConfig,
    *,
    fairness_value: int,
    equal_time: bool,
    share_gk: bool,
    prior_slots: dict,
    must_play: set | None,
) -> WithdrawResult:
    remaining = [p for p in players if p is not withdrawn and p != withdrawn]
    slots = [
        SlotAssignment(slot_index=s.slot_index, lineup=dict(s.lineup), locked=s.locked)
        for s in plan.slots
    ]
    before = {p: _count(slots, p) for p in remaining}
    spread_before = _spread(before, remaining)
    changes: list[dict] = []

    # Pull the withdrawn player out, noting the holes.
    gk_holes: dict[int, list[int]] = {}  # period → slot indices
    outfield_holes: list[tuple[int, Position]] = []
    for slot in slots:
        for pos, p in list(slot.lineup.items()):
            if p is withdrawn or p == withdrawn:
                del slot.lineup[pos]
                if pos == Position.GK:
                    gk_holes.setdefault(config.period_of(slot.slot_index), []).append(
                        slot.slot_index
                    )
                else:
                    outfield_holes.append((slot.slot_index, pos))

    counts = {p: _count(slots, p) for p in remaining}

    def load(p: Player) -> tuple:
        # Equal time: who has played least (this match + earlier tournament
        # matches). Competitive: spread the extra time evenly, keeping the
        # coach's weighting rather than levelling everyone.
        total = counts[p] + int(prior_slots.get(p, 0))
        if equal_time:
            return (total,)
        return (counts[p] - before[p], total)

    # Fair share of the match for an outfield-capable player once the withdrawn
    # player's time is spread out. With "Rotate keeper?" on, a keeper this would
    # push past it (beyond what evening-out can give back) is only used when
    # nobody else can go in goal; with it off, the best keeper always goes in.
    pool = [p for p in remaining if p.gk_status != GKTier.SPECIALIST]
    spec_time = sum(counts[p] for p in remaining if p.gk_status == GKTier.SPECIALIST)
    player_slots = len(slots) * config.players_per_slot - spec_time
    fair_share = -(-player_slots // len(pool)) if pool else 0

    # ── Goal: one replacement keeper per period ──────────────────────────────
    for period in sorted(gk_holes):
        idxs = gk_holes[period]
        best = None
        best_key = None
        for c in remaining:
            if any(slots[i].lineup.get(Position.GK) is c for i in idxs):
                continue
            moves = sum(1 for i in idxs if c in slots[i].lineup.values())
            projected = counts[c] + len(idxs) - moves
            # Outfield spots elsewhere can be handed on by the evening-out pass,
            # so a real keeper isn't passed over for time that can be given back.
            give_back = sum(
                1 for s in slots
                if s.slot_index not in idxs and c in s.outfield_players
            ) if equal_time else 0
            # Only when the coach chose "Rotate keeper?": otherwise a real
            # keeper always takes goal, whatever it does to their game time.
            over = (
                share_gk and c.gk_status != GKTier.SPECIALIST
                and projected - give_back > fair_share
            )
            key = (over, _KEEPER_TIER.get(c.gk_status, 2), moves, load(c), c.name)
            if best_key is None or key < best_key:
                best, best_key = c, key
        if best is None:
            continue  # nobody at all — left empty, flagged below
        for i in idxs:
            lineup = slots[i].lineup
            from_pos = next((pos for pos, p in lineup.items() if p is best), None)
            if from_pos is not None:
                del lineup[from_pos]
                outfield_holes.append((i, from_pos))
            else:
                counts[best] += 1
            lineup[Position.GK] = best
            changes.append(_change(i, Position.GK, withdrawn, best, "keeper", from_pos))

    # ── Down to a bare team: a resting specialist keeper goes back in goal ───
    # With no outfielder left on the bench, the only way to field a full team
    # is the specialist taking goal for that period and its stand-in keeper
    # moving out into the hole.
    for spec in (p for p in remaining if p.gk_status == GKTier.SPECIALIST):
        for period in sorted({config.period_of(i) for i, _ in outfield_holes}):
            idxs = [s.slot_index for s in slots if config.period_of(s.slot_index) == period]
            hole_at = {i: pos for i, pos in outfield_holes if i in idxs}
            stuck = any(not _bench(slots[i], remaining) for i in hole_at)
            resting = all(spec not in slots[i].lineup.values() for i in idxs)
            if not (stuck and resting):
                continue
            for i in idxs:
                lineup = slots[i].lineup
                stand_in = lineup.get(Position.GK)
                lineup[Position.GK] = spec
                counts[spec] += 1
                changes.append(_change(i, Position.GK, stand_in, spec, "keeper"))
                if stand_in is None:
                    continue
                if i in hole_at:
                    lineup[hole_at[i]] = stand_in
                    outfield_holes.remove((i, hole_at[i]))
                    changes.append(
                        _change(i, hole_at[i], withdrawn, stand_in, "cover", Position.GK)
                    )
                else:
                    counts[stand_in] -= 1

    # ── Outfield: a bench player comes on in each hole ───────────────────────
    outfield_holes.sort(key=lambda h: (h[0], str(h[1])))
    short: list[int] = []
    for i, pos in outfield_holes:
        lineup = slots[i].lineup
        # The player who left this spot: the withdrawn child, or the outfielder
        # who went in goal (already reported as a keeper change).
        bench = _bench(slots[i], remaining)
        if not bench:
            short.append(i)
            changes.append(_change(i, pos, withdrawn, None, "cover"))
            continue

        def fill_key(c: Player, i: int = i, pos: Position = pos) -> tuple:
            excess, subs = _subs_if_added(slots, i, c, config)
            misfit = 0 if picks_allow(c.preferred_positions, pos) else 1
            return (load(c), excess, misfit, subs, c.name)

        pick = min(bench, key=fill_key)
        lineup[pos] = pick
        counts[pick] += 1
        changes.append(_change(i, pos, withdrawn, pick, "cover"))

    # ── Evening out (equal time only, never worse than the coach had it) ─────
    if equal_time:
        allowed = max(1, spread_before)
        for _ in range(_MAX_BALANCE_SWAPS):
            if _spread(counts, remaining) <= allowed:
                break
            swap = _best_balance_swap(slots, remaining, counts, config)
            if swap is None:
                break
            i, pos, out_p, in_p = swap
            slots[i].lineup[pos] = in_p
            counts[out_p] -= 1
            counts[in_p] += 1
            changes.append(_change(i, pos, out_p, in_p, "balance"))

    new_plan = RotationPlan(slots=slots, warnings=[])
    violations = validate(new_plan, remaining, config, must_play)
    new_plan.warnings = ["VIOLATION: " + v for v in violations]
    new_plan.warnings.extend(soft_warnings(new_plan, remaining, config, fairness_value))
    for i in sorted(set(short)):
        new_plan.warnings.append(
            f"Not enough players: one short in slot {i + 1} after {withdrawn.name} withdrew"
        )

    fairness = [
        {"player": p.name, "before": before[p], "after": counts[p],
         "diff": counts[p] - before[p]}
        for p in remaining if counts[p] != before[p]
    ]
    changes.sort(key=lambda c: (c["slot_index"], c["reason"] != "keeper"))
    return WithdrawResult(plan=new_plan, changes=changes, fairness=fairness)


# ── helpers ───────────────────────────────────────────────────────────────────

def _count(slots: list[SlotAssignment], p: Player) -> int:
    return sum(1 for s in slots if p in s.lineup.values())


def _spread(counts: dict, players: list[Player]) -> int:
    """Game-time gap among outfield-capable players (a specialist keeper's time
    is set by goal duty, not the rotation, so it's left out)."""
    vals = [counts[p] for p in players if p.gk_status != GKTier.SPECIALIST]
    return max(vals) - min(vals) if vals else 0


def _bench(slot: SlotAssignment, players: list[Player]) -> list[Player]:
    """Who could come on in an outfield spot in this slot."""
    on = set(map(id, slot.lineup.values()))
    return [p for p in players if id(p) not in on and p.gk_status != GKTier.SPECIALIST]


def _changes_between(a: SlotAssignment, b: SlotAssignment) -> int:
    return len(set(map(id, b.lineup.values())) - set(map(id, a.lineup.values())))


def _subs_if_added(
    slots: list[SlotAssignment], i: int, c: Player, config: GameConfig,
) -> tuple[int, int]:
    """(sub-limit excess, sub count) at the mid-period boundaries either side of
    slot ``i`` if ``c`` joins its lineup."""
    trial = SlotAssignment(slot_index=i, lineup={**slots[i].lineup, "_trial": c})
    excess = subs = 0
    pairs = []
    if i > 0 and not config.is_period_start(i):
        pairs.append((slots[i - 1], trial))
    if i + 1 < len(slots) and not config.is_period_start(i + 1):
        pairs.append((trial, slots[i + 1]))
    for a, b in pairs:
        n = _changes_between(a, b)
        subs += n
        excess += max(0, n - config.mid_period_subs)
    return excess, subs


def _best_balance_swap(
    slots: list[SlotAssignment], players: list[Player], counts: dict, config: GameConfig,
) -> tuple[int, Position, Player, Player] | None:
    """One outfield swap: a most-played player off, a least-played bench player on,
    same position. Prefers keeping position picks and the sub limit."""
    pool = [p for p in players if p.gk_status != GKTier.SPECIALIST]
    hi = max(counts[p] for p in pool)
    lo = min(counts[p] for p in pool)
    best = None
    best_key = None
    for s in slots:
        bench = [p for p in _bench(s, pool) if counts[p] == lo]
        if not bench:
            continue
        for pos, out_p in s.lineup.items():
            if pos == Position.GK or out_p.gk_status == GKTier.SPECIALIST:
                continue
            if counts.get(out_p) != hi:
                continue
            for in_p in bench:
                misfit = 0 if picks_allow(in_p.preferred_positions, pos) else 1
                trial_lineup = dict(s.lineup)
                trial_lineup[pos] = in_p
                excess = 0
                i = s.slot_index
                trial = SlotAssignment(slot_index=i, lineup=trial_lineup)
                if i > 0 and not config.is_period_start(i):
                    excess += max(0, _changes_between(slots[i - 1], trial) - config.mid_period_subs)
                if i + 1 < len(slots) and not config.is_period_start(i + 1):
                    excess += max(0, _changes_between(trial, slots[i + 1]) - config.mid_period_subs)
                key = (misfit, excess, i, in_p.name, out_p.name)
                if best_key is None or key < best_key:
                    best, best_key = (i, pos, out_p, in_p), key
    return best


def _change(
    slot_index: int, pos: Position, out_p: Player | None, in_p: Player | None,
    reason: str, from_pos: Position | None = None,
) -> dict:
    return {
        "slot_index": slot_index,
        "position": pos.value,
        "player_out": out_p.name if out_p else None,
        "player_in": in_p.name if in_p else None,
        "reason": reason,
        "from_position": from_pos.value if from_pos else None,
    }


# ══ Add back ═══════════════════════════════════════════════════════════════════
# The reverse: a child who was taken out (or wasn't picked) turns up after all.
# Same promise — the coach's plan stays put except where the child goes in:
#
# 1. **Goal** — a returning *real* keeper takes back goal from a stand-in. With
#    "Rotate keeper?" off a specialist keeper takes every period and a preferred
#    keeper takes the periods a lesser keeper was covering; with it on, a
#    specialist takes periods only up to a fair share of the match. The stand-in
#    goes to the bench for those slots.
# 2. **Gaps** — if the team was playing short anywhere, they fill that first.
# 3. **Outfield** — they take over from the most-played child, one spot at a
#    time, until they have a fair share: their picked positions first, then the
#    sub limit, then next to time they already have (one sub, not two).
# 4. **Evening out** — in equal-time plans the same one-for-one swaps as
#    withdrawal keep the gap no wider than it was (and at most 1).


def add_back_player(
    plan: RotationPlan,
    returning: Player,
    players: list[Player],
    config: GameConfig,
    *,
    fairness_value: int = 0,
    equal_time: bool = True,
    share_gk: bool = False,
    granular: bool = False,
    prior_slots: dict | None = None,
    previous_match_zero_slot_players: set | None = None,
) -> WithdrawResult:
    """Put ``returning`` into ``plan`` with minimal disruption.

    ``players`` is everyone in the match afterwards (``returning`` included).
    Change reasons: "keeper", "fill" (a gap the team was short), "share"
    (took over a spot so they get fair time), "balance". The input plan is not
    modified.
    """
    with position_mode(granular):
        return _add_back(
            plan, returning, players, config,
            fairness_value=fairness_value, equal_time=equal_time,
            share_gk=share_gk, prior_slots=prior_slots or {},
            must_play=previous_match_zero_slot_players,
        )


def _add_back(
    plan: RotationPlan,
    returning: Player,
    players: list[Player],
    config: GameConfig,
    *,
    fairness_value: int,
    equal_time: bool,
    share_gk: bool,
    prior_slots: dict,
    must_play: set | None,
) -> WithdrawResult:
    r = returning
    everyone = list(players) if any(p is r for p in players) else [*players, r]
    others = [p for p in everyone if p is not r]
    slots = [
        SlotAssignment(slot_index=s.slot_index, lineup=dict(s.lineup), locked=s.locked)
        for s in plan.slots
    ]
    counts = {p: _count(slots, p) for p in everyone}
    before = dict(counts)
    spread_before = _spread({p: counts[p] for p in others}, others)
    changes: list[dict] = []
    share = share_gk and len(everyone) > config.players_per_slot

    def total(p: Player) -> int:
        # This match plus earlier/other tournament matches (cumulative fairness).
        return counts[p] + int(prior_slots.get(p, 0))

    all_pos = [Position(p) for p in config.all_positions()]

    # ── 1. Goal ─────────────────────────────────────────────────────────────
    periods: dict[int, list[int]] = {}
    for s in slots:
        periods.setdefault(config.period_of(s.slot_index), []).append(s.slot_index)
    my_tier = _KEEPER_TIER.get(r.gk_status, 2)
    if r.gk_status in (GKTier.SPECIALIST, GKTier.PREFERRED):
        if r.gk_status == GKTier.SPECIALIST and share:
            # Fair share for everyone, the specialist counted in the pool.
            match_slots = len(slots) * config.players_per_slot
            budget = max(len(periods[0]), match_slots // len(everyone))
        else:
            budget = len(slots)

        def keeper_of(idxs: list[int]) -> Player | None:
            return slots[idxs[0]].lineup.get(Position.GK)

        wanted = []
        for period, idxs in periods.items():
            g = keeper_of(idxs)
            g_tier = _KEEPER_TIER.get(g.gk_status, 2) if g else 3
            if r.gk_status == GKTier.SPECIALIST or g_tier > my_tier:
                wanted.append((-g_tier, -(counts[g] if g else 0), period))
        for _, _, period in sorted(wanted):
            idxs = periods[period]
            if counts[r] + len(idxs) > budget:
                continue
            for i in idxs:
                lineup = slots[i].lineup
                g = lineup.get(Position.GK)
                lineup[Position.GK] = r
                counts[r] += 1
                changes.append(_change(i, Position.GK, g, r, "keeper"))
                if g is None:
                    continue
                # Team was short here: the stand-in keeper fills the gap
                # instead of going to the bench.
                gap = [p for p in all_pos if p != Position.GK and p not in lineup]
                if gap:
                    picks = g.preferred_positions
                    pos = min(gap, key=lambda p: (not picks_allow(picks, p), str(p)))
                    lineup[pos] = g
                    changes.append(_change(i, pos, None, g, "fill", Position.GK))
                else:
                    counts[g] -= 1

    # ── 2. Gaps the team was short ──────────────────────────────────────────
    for s in slots:
        if r in s.lineup.values() or r.gk_status == GKTier.SPECIALIST:
            continue
        missing = [p for p in all_pos if p not in s.lineup and p != Position.GK]
        if not missing:
            continue
        pos = min(missing, key=lambda p: (not picks_allow(r.preferred_positions, p), str(p)))
        s.lineup[pos] = r
        counts[r] += 1
        changes.append(_change(s.slot_index, pos, None, r, "fill"))

    # ── 3. Outfield: take over from the most-played ─────────────────────────
    # Each step hands one spot from a child with 2+ more slots than them; it
    # stops once nobody has, i.e. the gap involving them is at most 1.
    if r.gk_status != GKTier.SPECIALIST:
        for _ in range(len(slots)):
            best = None
            best_key = None
            for s in slots:
                if r in s.lineup.values():
                    continue
                for pos, o in s.lineup.items():
                    if pos == Position.GK or o.gk_status == GKTier.SPECIALIST:
                        continue
                    if total(o) <= total(r) + 1:
                        continue  # wouldn't make things fairer
                    trial = {**s.lineup, pos: r}
                    excess, subs = _boundary_cost(slots, s.slot_index, trial, config)
                    misfit = 0 if picks_allow(r.preferred_positions, pos) else 1
                    key = (-total(o), misfit, excess, subs, s.slot_index, o.name)
                    if best_key is None or key < best_key:
                        best, best_key = (s.slot_index, pos, o), key
            if best is None:
                break
            i, pos, o = best
            slots[i].lineup[pos] = r
            counts[r] += 1
            counts[o] -= 1
            changes.append(_change(i, pos, o, r, "share"))

    # ── 4. Evening out ──────────────────────────────────────────────────────
    if equal_time:
        allowed = max(1, spread_before)
        for _ in range(_MAX_BALANCE_SWAPS):
            if _spread(counts, everyone) <= allowed:
                break
            swap = _best_balance_swap(slots, everyone, counts, config)
            if swap is None:
                break
            i, pos, out_p, in_p = swap
            slots[i].lineup[pos] = in_p
            counts[out_p] -= 1
            counts[in_p] += 1
            changes.append(_change(i, pos, out_p, in_p, "balance"))

    new_plan = RotationPlan(slots=slots, warnings=[])
    violations = validate(new_plan, everyone, config, must_play)
    new_plan.warnings = ["VIOLATION: " + v for v in violations]
    new_plan.warnings.extend(soft_warnings(new_plan, everyone, config, fairness_value))
    fairness = [
        {"player": p.name, "before": before[p], "after": counts[p],
         "diff": counts[p] - before[p]}
        for p in everyone if counts[p] != before[p]
    ]
    changes.sort(key=lambda c: (c["slot_index"], c["reason"] != "keeper"))
    return WithdrawResult(plan=new_plan, changes=changes, fairness=fairness)


def _boundary_cost(
    slots: list[SlotAssignment], i: int, lineup: dict, config: GameConfig,
) -> tuple[int, int]:
    """(sub-limit excess, sub count) at the mid-period boundaries either side of
    slot ``i`` if its lineup became ``lineup``."""
    trial = SlotAssignment(slot_index=i, lineup=lineup)
    excess = subs = 0
    if i > 0 and not config.is_period_start(i):
        n = _changes_between(slots[i - 1], trial)
        subs += n
        excess += max(0, n - config.mid_period_subs)
    if i + 1 < len(slots) and not config.is_period_start(i + 1):
        n = _changes_between(trial, slots[i + 1])
        subs += n
        excess += max(0, n - config.mid_period_subs)
    return excess, subs
