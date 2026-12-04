"""Rotation engine -- main entry point for generating a RotationPlan.

Usage:
    from backend.algorithm.rotation_engine import generate_rotation
    from backend.models.match import Match, Squad

    plan = generate_rotation(squad, match)
    # plan.slots -- list of SlotAssignments (8 for 5v5, 4 for 9v9, etc.)
    # plan.warnings -- any soft warnings (e.g. emergency GK used)
"""
from __future__ import annotations

import random
from collections import defaultdict

from backend.algorithm.gk_selector import select_gk_for_slots
from backend.algorithm.skill_balancer import balance_skills
from backend.algorithm.time_balancer import compute_target_slots
from backend.algorithm.validator import (
    EQUAL_FAIRNESS_MAX,
    bench_streak_limit,
    soft_warnings,
    validate,
)
from backend.models.game_config import DEFAULT_CONFIG, GameConfig
from backend.models.match import Match, Squad
from backend.models.player import GKTier, Player
from backend.models.rotation import (
    Position,
    RotationPlan,
    SlotAssignment,
    is_def_position,
    move_keeps_picks,
    picks_allow,
    position_mode,
    position_type,
)


def _resolve_config(match: Match) -> GameConfig:
    return match.game_config or DEFAULT_CONFIG


def _fairness_value_for(match: Match) -> int:
    """The 0-100 slider position, deriving one for matches that only carry the
    legacy `fairness` string."""
    fairness_value = getattr(match, "fairness_value", 0)
    if fairness_value == 0 and match.fairness == "competitive":
        fairness_value = 60
    return fairness_value


def _is_equal_time(match: Match, fairness_value: int) -> bool:
    """True when the plan targets equal time (mirrors ``compute_target_slots``)."""
    return not (match.fairness == "competitive" and fairness_value > EQUAL_FAIRNESS_MAX)


def generate_rotation(
    squad: Squad,
    match: Match,
    prior_slots: dict | None = None,
    previous_match_zero_slot_players: set | None = None,
    specialist_gk_max_slots: int | None = None,
) -> RotationPlan:
    """Generate a full rotation plan (see ``_generate_rotation``), reading position
    picks in the squad's granular/band mode for the whole run."""
    with position_mode(match.granular_positions):
        return _generate_rotation(
            squad, match, prior_slots, previous_match_zero_slot_players, specialist_gk_max_slots,
        )


def _generate_rotation(
    squad: Squad,
    match: Match,
    prior_slots: dict | None = None,
    previous_match_zero_slot_players: set | None = None,
    specialist_gk_max_slots: int | None = None,
) -> RotationPlan:
    """Generate a full rotation plan for the match.

    Args:
        squad: available players for this match
        match: match configuration
        prior_slots: optional {Player: int} mapping players to slots already played
            in earlier matches of the same tournament day (cross-match fairness).
        previous_match_zero_slot_players: optional set of Players who sat out the
            entire immediately preceding tournament match. They are guaranteed at
            least 1 slot this match (consecutive sit-out hard constraint).
        specialist_gk_max_slots: optional cap on how many goal slots a specialist
            keeper may take this match — used by tournaments (when GK sharing is on)
            to spread the keeper's total goal time across the day. ``None`` = no cap.

    Raises:
        ValueError: if the squad is too small to fill a lineup
    """
    config = _resolve_config(match)
    rotation_intensity = match.rotation_intensity
    players = squad.available
    n = len(players)
    num_slots = config.total_slots

    if n < config.players_per_slot:
        raise ValueError(
            f"Squad too small: need at least {config.players_per_slot} players, got {n}"
        )

    # Step 1: Determine GK per slot (same GK for both sub-periods of a period)
    gk_assignments, warnings = select_gk_for_slots(
        players, num_slots, squad_size=n, players_per_slot=config.players_per_slot,
        share_gk=match.share_gk,
        specialist_max_slots=specialist_gk_max_slots,
        slots_per_period=config.slots_per_period,
    )

    # Identify non-specialist players who will cover GK slots (ordered, de-duped by identity)
    seen_ids: set = set()
    non_specialist_gk_players = []
    for p in gk_assignments:
        if p is not None and p.gk_status != GKTier.SPECIALIST and id(p) not in seen_ids:
            seen_ids.add(id(p))
            non_specialist_gk_players.append(p)

    # Step 2: Compute target slot counts per player
    total_player_slots = num_slots * config.players_per_slot
    # Parse fairness_value from the slider (stored as 0-100 on match)
    fairness_value = _fairness_value_for(match)

    # Pre-allocate specialist GK slots so the time balancer distributes
    # only the remaining outfield slots among non-specialist players.
    # Without this, the balancer targets 1 slot each for 10 players but the
    # specialist GK always takes 2, leaving cross-match balancing unable to
    # correctly rotate who sits out.
    specialist_gk_targets: dict = {}
    outfield_players = players
    outfield_total_slots = total_player_slots
    if any(p.gk_status == GKTier.SPECIALIST for p in players):
        specialist_gk_set = {p for p in players if p.gk_status == GKTier.SPECIALIST}
        for p in specialist_gk_set:
            gk_slot_count = sum(1 for gk in gk_assignments if gk is p)
            specialist_gk_targets[p] = gk_slot_count
        outfield_players = [p for p in players if p not in specialist_gk_set]
        outfield_total_slots = total_player_slots - sum(specialist_gk_targets.values())

    outfield_prior = (
        {p: v for p, v in prior_slots.items() if p in outfield_players}
        if prior_slots else None
    )
    outfield_must_play = (
        {p for p in previous_match_zero_slot_players if p in outfield_players}
        if previous_match_zero_slot_players else None
    )
    outfield_targets = compute_target_slots(
        outfield_players, outfield_total_slots, non_specialist_gk_players,
        fairness=match.fairness, fairness_value=fairness_value,
        prior_slots=outfield_prior, must_play=outfield_must_play,
    )
    targets = {**specialist_gk_targets, **outfield_targets}

    # Pre-compute future GK slots for each player (slots not yet processed).
    future_gk: dict = defaultdict(int)
    for gk in gk_assignments:
        if gk is not None:
            future_gk[id(gk)] += 1

    # Step 3: Build slot assignments
    plan = _build_slots(
        players, gk_assignments, targets, future_gk, num_slots, config, rotation_intensity,
        must_play=previous_match_zero_slot_players,
    )
    plan.warnings.extend(warnings)

    # Step 4: Skill balance optimisation (soft preference)
    plan = balance_skills(plan, config)

    # Step 4a: Even out playing time, then break long bench runs using swaps
    # that leave playing time untouched
    plan = _even_out_time(
        plan, players, targets, config, rotation_intensity=rotation_intensity,
        equal_time=_is_equal_time(match, fairness_value),
    )
    plan = _break_bench_runs(plan, players, config, rotation_intensity=rotation_intensity)

    # Step 4b: Restore position consistency — skip only at high rotation.
    # High rotation (70+) intentionally shuffles positions between H1 and H2.
    if rotation_intensity < 70:
        plan = _align_mid_quarter_positions(plan, config)

    # Step 5: Validate — hard violations first, then the soft coaching flags
    violations = validate(plan, players, config, previous_match_zero_slot_players)
    if violations:
        plan.warnings.extend(["VIOLATION: " + v for v in violations])
    plan.warnings.extend(soft_warnings(plan, players, config, fairness_value))

    return plan


def adjust_rotation(
    original_plan: RotationPlan,
    edits: dict[int, dict[str, str]],
    squad: Squad,
    match: Match,
    previous_match_zero_slot_players: set | None = None,
) -> tuple[RotationPlan, list[dict]]:
    """Re-generate unlocked slots around manual edits (see ``_adjust_rotation``),
    in the squad's granular/band position mode."""
    with position_mode(match.granular_positions):
        return _adjust_rotation(
            original_plan, edits, squad, match, previous_match_zero_slot_players,
        )


def _adjust_rotation(
    original_plan: RotationPlan,
    edits: dict[int, dict[str, str]],
    squad: Squad,
    match: Match,
    previous_match_zero_slot_players: set | None = None,
) -> tuple[RotationPlan, list[dict]]:
    """Re-generate unlocked slots around manual edits.

    Args:
        original_plan: the current rotation plan
        edits: {slot_index: {position_key: player_name}} — manual changes
        squad: full squad
        match: match config

    Returns:
        (new_plan, fairness_warnings) where fairness_warnings is a list of
        {player, before, after, diff} dicts for players whose time changed.
    """
    config = _resolve_config(match)
    players = squad.available
    player_by_name = {p.name: p for p in players}

    # Count slots per player in the original plan (for fairness diff)
    original_counts = {p: original_plan.slot_count_for_player(p) for p in players}

    # Apply edits and mark those slots as locked
    new_slots = []
    for slot in original_plan.slots:
        new_slot = SlotAssignment(slot_index=slot.slot_index, locked=slot.locked)
        new_slot.lineup = dict(slot.lineup)

        if slot.slot_index in edits:
            # Apply manual edit
            for pos_key, player_name in edits[slot.slot_index].items():
                pos = Position(pos_key)
                player = player_by_name.get(player_name)
                if player:
                    new_slot.lineup[pos] = player
            new_slot.locked = True

        new_slots.append(new_slot)

    # Identify locked vs unlocked slot indices
    unlocked_indices = [s.slot_index for s in new_slots if not s.locked]

    if not unlocked_indices:
        # Everything is locked — just validate and return
        plan = RotationPlan(slots=new_slots, warnings=list(original_plan.warnings))
        violations = validate(plan, players, config, previous_match_zero_slot_players)
        plan.warnings = ["VIOLATION: " + v for v in violations]
        plan.warnings.extend(
            soft_warnings(plan, players, config, _fairness_value_for(match))
        )
        return plan, _fairness_diff(original_counts, plan, players)

    rotation_intensity = match.rotation_intensity
    num_slots = config.total_slots
    total_player_slots = num_slots * config.players_per_slot
    fairness_value = _fairness_value_for(match)

    gk_assignments_orig, _ = select_gk_for_slots(
        players, num_slots, squad_size=len(players),
        players_per_slot=config.players_per_slot,
        share_gk=match.share_gk,
        slots_per_period=config.slots_per_period,
    )
    non_specialist_gk = []
    seen: set = set()
    for p in gk_assignments_orig:
        if p is not None and p.gk_status != GKTier.SPECIALIST and id(p) not in seen:
            seen.add(id(p))
            non_specialist_gk.append(p)

    specialist_gk_targets_adj: dict = {}
    adj_outfield_players = players
    adj_outfield_total = total_player_slots
    if any(p.gk_status == GKTier.SPECIALIST for p in players):
        specialist_gk_set = {p for p in players if p.gk_status == GKTier.SPECIALIST}
        for p in specialist_gk_set:
            gk_slot_count = sum(1 for gk in gk_assignments_orig if gk is p)
            specialist_gk_targets_adj[p] = gk_slot_count
        adj_outfield_players = [p for p in players if p not in specialist_gk_set]
        adj_outfield_total = total_player_slots - sum(specialist_gk_targets_adj.values())

    adj_outfield_must_play = (
        {p for p in previous_match_zero_slot_players if p in adj_outfield_players}
        if previous_match_zero_slot_players else None
    )
    adj_outfield_targets = compute_target_slots(
        adj_outfield_players, adj_outfield_total, non_specialist_gk,
        fairness=match.fairness, fairness_value=fairness_value,
        must_play=adj_outfield_must_play,
    )
    targets = {**specialist_gk_targets_adj, **adj_outfield_targets}

    # GK for all slots — reuse original GK assignments
    future_gk: dict = defaultdict(int)
    for gk in gk_assignments_orig:
        if gk is not None:
            future_gk[id(gk)] += 1

    # Build full plan: locked slots are pre-filled (counts tracked correctly),
    # unlocked slots are regenerated using full targets.
    locked_slot_map = {s.slot_index: s for s in new_slots if s.locked}
    merged_plan = _build_slots(
        players, gk_assignments_orig, targets, future_gk, num_slots, config, rotation_intensity,
        pre_filled_slots=locked_slot_map, must_play=previous_match_zero_slot_players,
    )

    plan = RotationPlan(slots=merged_plan.slots, warnings=[])

    # Skill balance on unlocked slots only
    plan = balance_skills(plan, config)
    plan = _even_out_time(
        plan, players, targets, config,
        locked=set(locked_slot_map), rotation_intensity=rotation_intensity,
        equal_time=_is_equal_time(match, fairness_value),
    )
    if rotation_intensity < 70:
        plan = _align_mid_quarter_positions(plan, config)

    violations = validate(plan, players, config, previous_match_zero_slot_players)
    if violations:
        plan.warnings.extend(["VIOLATION: " + v for v in violations])
    plan.warnings.extend(soft_warnings(plan, players, config, fairness_value))

    fairness_warnings = _fairness_diff(original_counts, plan, players)
    return plan, fairness_warnings


def _fairness_diff(
    original_counts: dict, new_plan: RotationPlan, players: list,
) -> list[dict]:
    """Return list of {player, before, after, diff} for players whose slot count changed."""
    warnings = []
    for p in players:
        before = original_counts.get(p, 0)
        after = new_plan.slot_count_for_player(p)
        if before != after:
            warnings.append({
                "player": p.name,
                "before": before,
                "after": after,
                "diff": after - before,
            })
    return warnings


def _align_mid_quarter_positions(
    plan: RotationPlan, config: GameConfig,
) -> RotationPlan:
    """Swap outfield positions at each mid-period sub point so carried players keep
    the position they held in the slot before (any number of slots per period).

    Only swaps position *labels* within a slot — never changes which players
    are on the pitch — so sub limits and playing-time constraints are unaffected.
    DEF-restriction is explicitly checked before any swap.
    """
    outfield_pos_keys = config.formation.outfield_positions()
    # Walk every within-period transition in order, so alignment carries through
    # all of a period's slots (slot k → k+1, never across a period break).
    for k in range(1, len(plan.slots)):
        if config.is_period_start(k):
            continue
        h1 = plan.slots[k - 1]
        h2 = plan.slots[k]
        # Skip transitions where either slot was manually edited by the coach
        if h1.locked or h2.locked:
            continue
        for pos_key in outfield_pos_keys:
            pos = Position(pos_key)
            h1_player = h1.lineup.get(pos)
            if h1_player is None:
                continue
            # Find where this player ended up in H2
            h2_pos = next(
                (p for p, pl in h2.lineup.items() if pl is h1_player and p != Position.GK),
                None,
            )
            if h2_pos is None or h2_pos == pos:
                continue  # went to bench, or already correct
            # Swap with whoever occupies `pos` in H2
            h2_occupant = h2.lineup.get(pos)
            if h2_occupant is None:
                continue
            # Skip if either player would end up in DEF while def_restricted
            if is_def_position(pos) and h1_player.def_restricted:
                continue
            if is_def_position(h2_pos) and h2_occupant.def_restricted:
                continue
            if not (move_keeps_picks(h1_player, h2_pos, pos)
                    and move_keeps_picks(h2_occupant, pos, h2_pos)):
                continue
            # Skip if moving h2_occupant to h2_pos would give them a 3rd position type
            h2_pos_label = position_type(h2_pos)
            occupant_positions = {
                position_type(p)
                for s in plan.slots for p, pl in s.lineup.items()
                if pl is h2_occupant and p != Position.GK
            }
            if h2_pos_label not in occupant_positions and len(occupant_positions) >= 2:
                continue
            h2.lineup[pos] = h1_player
            h2.lineup[h2_pos] = h2_occupant
    return plan


def _build_slots(
    players: list,
    gk_assignments: list,
    targets: dict,
    future_gk: dict,
    num_slots: int,
    config: GameConfig,
    rotation_intensity: int = 50,
    pre_filled_slots: dict | None = None,
    must_play: set | None = None,
) -> RotationPlan:
    """Assign players to all slots respecting constraints.

    pre_filled_slots: optional dict[slot_index → SlotAssignment] for locked slots.
    Locked slots are inserted as-is and their players are counted into slot_counts
    so the algorithm correctly budgets the remaining unlocked slots.
    must_play: optional set of players who must be prioritised into slots ahead of
    others whenever they still have budget (consecutive sit-out hard constraint).
    """
    outfield_count = config.formation.outfield_count
    slot_counts: dict = defaultdict(int)
    position_sets: dict = defaultdict(set)
    slots: list = []
    remaining_gk = dict(future_gk)
    pre_filled = pre_filled_slots or {}

    # Pre-populate counts from locked slots so the algorithm knows about them
    for pre_slot in pre_filled.values():
        for pos, player in pre_slot.lineup.items():
            slot_counts[player] += 1
            position_sets[player].add(position_type(pos))
            if pos == Position.GK:
                remaining_gk[id(player)] = max(0, remaining_gk.get(id(player), 0) - 1)

    for slot_index in range(num_slots):
        # Use pre-filled (locked) slot as-is, counts already recorded above
        if slot_index in pre_filled:
            slots.append(pre_filled[slot_index])
            continue

        gk_player = gk_assignments[slot_index]
        slot = SlotAssignment(slot_index=slot_index)

        if gk_player is not None:
            slot.lineup[Position.GK] = gk_player
            slot_counts[gk_player] += 1
            position_sets[gk_player].add("GK")
            remaining_gk[id(gk_player)] = max(0, remaining_gk.get(id(gk_player), 0) - 1)

        is_mid_period = not config.is_period_start(slot_index)
        prev_slot = slots[-1] if slots else None

        # How long each player has been sitting *right now* — used only to break
        # ties between players on equal game time (see _select_outfield).
        streaks = _bench_streaks(players, slots)

        if is_mid_period and prev_slot is not None:
            outfield_players = _select_outfield_mid_period(
                players, gk_player, prev_slot, targets, slot_counts, remaining_gk,
                outfield_count, config.mid_period_subs, must_play, streaks,
            )
        else:
            outfield_candidates = _eligible_outfield(
                players, gk_player, targets, slot_counts, remaining_gk
            )
            outfield_players = _select_outfield(
                outfield_candidates, targets, slot_counts, remaining_gk, outfield_count,
                must_play, streaks,
            )
            if len(outfield_players) < outfield_count:
                # Everyone with budget left is already on — never field a short
                # team. Top up with whoever has played least (the time-balancing
                # passes after this even it out). Rare at 2 slots per period; at 1
                # slot per period every slot is a period start, so it matters.
                taken = {id(p) for p in outfield_players} | {id(gk_player)}
                extras = sorted(
                    (p for p in players
                     if id(p) not in taken and p.gk_status != GKTier.SPECIALIST),
                    key=lambda p: (slot_counts[p], -streaks.get(id(p), 0)),
                )
                outfield_players = outfield_players + extras[
                    :outfield_count - len(outfield_players)
                ]

        _assign_outfield_positions(
            slot, outfield_players, position_sets, slot_counts, config, rotation_intensity,
        )
        slots.append(slot)

    return RotationPlan(slots=slots)


def _players_on_long_runs(
    plan: RotationPlan, players: list, config: GameConfig | None = None,
) -> int:
    """How far this plan's bench runs overshoot ``bench_streak_limit``, summed over players.

    A total rather than a headcount: a headcount rates a 5-slot run exactly as bad
    as a 3-slot one, so the run-breaker rejected every swap that *shortened* a run
    without fully curing it and left the worst runs untouched. Weighing the
    overshoot means a 5 → 3 move is progress and gets taken, and the objective
    still reaches 0 only when no one sits out more than the limit.
    """
    limit = bench_streak_limit(config)
    total = 0
    for p in players:
        longest = current = 0
        for slot in plan.slots:
            if any(sp is p for sp in slot.players):
                current = 0
            else:
                current += 1
                longest = max(longest, current)
        total += max(0, longest - limit)
    return total


def _bench_run_slots(plan: RotationPlan, player: Player) -> list:
    """Slot indices making up this player's longest bench run."""
    best: list = []
    current: list = []
    for i, slot in enumerate(plan.slots):
        if any(sp is player for sp in slot.players):
            current = []
        else:
            current.append(i)
            if len(current) > len(best):
                best = list(current)
    return best


def _position_types(plan: RotationPlan, player: Player) -> set:
    """Distinct normalised OUTFIELD position types this player holds across the plan.

    Goal is excluded deliberately. This feeds the run-breaker's "don't widen
    position variety" guard, which exists to respect the coach's rotation-intensity
    setting — an outfield concern. Counting GK as a type made keepers the hardest
    players to move: a keeper who plays one outfield position already has two
    "types", so every compensating swap looked like a widening and was refused,
    which is precisely why keepers were the ones left sitting out long blocks.
    """
    return {
        position_type(pos)
        for slot in plan.slots
        for pos, pl in slot.lineup.items()
        if pl is player and pos != Position.GK
    }


def _mid_period_sub_excess(plan: RotationPlan, config: GameConfig) -> int:
    """Total mid-period changes above the configured sub limit.

    A count rather than a yes/no because ``mid_period_subs`` is a *soft* cap —
    fielding a full team on fair time legitimately breaches it, so plans arrive
    here already over budget. Run-breaking swaps are held to "no worse than they
    found it"; demanding an unbreached plan would disable the pass exactly on the
    squeezed squads that need it most.
    """
    excess = 0
    for i in range(1, len(plan.slots)):
        if config.is_period_start(i):  # period boundary — a different, looser limit applies
            continue
        prev_ids = {id(p) for p in plan.slots[i - 1].players}
        changes = sum(1 for p in plan.slots[i].players if id(p) not in prev_ids)
        excess += max(0, changes - config.mid_period_subs)
    return excess


def _eligible_for(player: Player, pos: Position) -> bool:
    """Position eligibility, including the hard DEF restriction."""
    if is_def_position(pos) and player.def_restricted:
        return False
    return _can_play_position(player, pos)


def _max_pos_types(config: GameConfig, rotation_intensity: int) -> int:
    """Position types one player may accumulate at this rotation-intensity setting.

    Same formula as ``_assign_outfield_positions`` — 0 (specialist) → 1 type,
    50 → ~2, 100 (all-rounder) → every type in the formation.
    """
    types = {position_type(k) for k in config.formation.outfield_positions()}
    return max(1, round(1 + (len(types) - 1) * rotation_intensity / 100))


def _break_bench_runs(
    plan: RotationPlan, players: list, config: GameConfig, locked: set | None = None,
    rotation_intensity: int = 50,
) -> RotationPlan:
    """Break up long bench runs without moving anyone's total playing time.

    Every change here is a *compensating pair*: if A sits in slot s while B plays,
    and A plays in slot t while B sits, we exchange them in both slots at once. A
    gains slot s and loses slot t, B the reverse, so both totals are exactly what
    they were — the fix cannot cost anyone a minute, which is the whole point in a
    tool whose promise is equal time.

    Single-slot swaps were tried first and rejected: reordering the selection to
    favour players on a run cut runs further but pushed 9-player squads from 14% to
    79% of plans with a >1 slot playing-time gap. Trading equal time for run-breaking
    is the wrong way round, so this pass only makes moves that are free.

    Runs that survive are genuinely unbreakable at fixed playing time, and
    ``soft_warnings`` still flags them for the coach.
    """
    locked = locked or set()
    # What the coach's rotation setting says a player may accumulate. The guard
    # below used to freeze each player's variety at whatever the plan happened to
    # produce, which on "All-rounder" refused swaps the coach had explicitly asked
    # for — and left keepers (one goal period + one outfield position = already
    # "two types") sitting out the longest blocks of anyone.
    type_cap = _max_pos_types(config, rotation_intensity)
    limit = bench_streak_limit(config)
    outfield_only = [
        p for p in players if p.gk_status != GKTier.SPECIALIST
    ]

    def positions_of(slot: SlotAssignment, player: Player) -> list:
        return [pos for pos, pl in slot.lineup.items() if pl is player and pos != Position.GK]

    improved = True
    guard = 0
    # Each accepted swap can unblock another; a handful of passes is plenty and
    # the guard keeps this bounded no matter what the squad looks like.
    while improved and guard < 4:
        improved = False
        guard += 1
        for a in outfield_only:
            run = _bench_run_slots(plan, a)
            if len(run) <= limit:
                continue
            # Prefer breaking the run in the middle — that splits it into two
            # short runs rather than shaving one slot off the end.
            for s in sorted(run, key=lambda i: -min(i - run[0], run[-1] - i)):
                if s in locked:
                    continue
                swapped = False
                for pos_s, b in list(plan.slots[s].lineup.items()):
                    if pos_s == Position.GK or b is a or b.gk_status == GKTier.SPECIALIST:
                        continue
                    if not _eligible_for(a, pos_s):
                        continue
                    # A slot where A plays and B does not — the compensating half.
                    for t, slot_t in enumerate(plan.slots):
                        if t == s or t in locked:
                            continue
                        if any(sp is b for sp in slot_t.players):
                            continue
                        a_positions = positions_of(slot_t, a)
                        if not a_positions:
                            continue
                        pos_t = a_positions[0]
                        if not _eligible_for(b, pos_t):
                            continue
                        before = _players_on_long_runs(plan, players, config)
                        subs_before = _mid_period_sub_excess(plan, config)
                        types_before = (_position_types(plan, a), _position_types(plan, b))
                        plan.slots[s].lineup[pos_s] = a
                        plan.slots[t].lineup[pos_t] = b
                        types_after = (_position_types(plan, a), _position_types(plan, b))
                        if (
                            _players_on_long_runs(plan, players, config) < before
                            and _mid_period_sub_excess(plan, config) <= subs_before
                            # Variety may grow up to the coach's rotation-intensity
                            # cap, never past it — and never past where a player
                            # already sits if the plan put them over.
                            and all(
                                len(after) <= max(len(bef), type_cap)
                                for bef, after in zip(types_before, types_after, strict=True)
                            )
                        ):
                            improved = swapped = True
                            break
                        # Not an improvement (e.g. it just moved the run to B) — undo.
                        plan.slots[s].lineup[pos_s] = b
                        plan.slots[t].lineup[pos_t] = a
                    if swapped:
                        break
                if swapped:
                    break
    return plan


def _even_out_time(
    plan: RotationPlan, players: list, targets: dict, config: GameConfig,
    locked: set | None = None, rotation_intensity: int = 50, equal_time: bool = False,
) -> RotationPlan:
    """Move single outfield slots from players over their target to players under it.

    The slot-by-slot builder has no lookahead, so it regularly strands someone
    (typically the backup keeper, whose outfield chances are squeezed into the
    periods they're not in goal) a slot or two short while another child plays
    extra. Worst case before this pass: 9v9 halves with 11–12 players had a 2-slot
    gap in every plan. Each move here
    gives one slot from A (over target) to B (under target) in a slot where A plays
    outfield and B sits, keeping B within their position picks and the rotation
    setting's position variety. Moves that add no mid-period sub-limit excess are
    preferred; the sub limit is soft (fair time wins — see DEVELOPMENT_PLAN
    "Lessons"), so failing that the least-excess move is taken.

    Runs for every non-default slots-per-period plan, and for default 2-slot plans
    on equal time. Measured 2026-12-04 over 30 seeds × every size/squad/keeper mix:
    on equal time it cut plans with a >1-slot outfield gap from 26–65% to 2–3%
    across 5v5–9v9 without lengthening any bench run. 2-slot *competitive* plans
    skip it: there it pushed towards the skill-weighted targets and raised
    playing-time flags in 5v5–7v7 (e.g. 55% → 63%), so they stay as they were.
    """
    if config.slots_per_period == 2 and not equal_time:
        return plan
    locked = locked or set()
    type_cap = _max_pos_types(config, rotation_intensity)
    outfield = [p for p in players if p.gk_status != GKTier.SPECIALIST]

    def count(p: Player) -> int:
        return plan.slot_count_for_player(p)

    for _ in range(4 * len(plan.slots)):
        over = sorted(
            (p for p in outfield if count(p) > targets.get(p, 0)),
            key=lambda p: targets.get(p, 0) - count(p),
        )
        under = sorted(
            (p for p in outfield if count(p) < targets.get(p, 0)),
            key=lambda p: count(p) - targets.get(p, 0),
        )
        if not over or not under:
            break
        # Cheapest legal move: prefer one that adds no sub-limit excess; fair time
        # wins over the (soft) sub limit, so otherwise take the least-excess move.
        # A direct A→B hand-over is tried first; when there's none (e.g. the over
        # player only plays outfield while B is in goal) a two-step chain A→C, C→B
        # through a third player leaves C's total unchanged.
        excess_before = _mid_period_sub_excess(plan, config)
        best = None
        for b in under:
            for a in over:
                best = _cheapest_handover(
                    plan, config, a, b, outfield, locked, type_cap, excess_before, best,
                )
                if best is not None and best[0] <= 0:
                    break
            if best is not None and best[0] <= 0:
                break
        if best is None:
            break
        for slot, pos, player in best[1]:
            slot.lineup[pos] = player
    return plan


def _handover_options(
    plan: RotationPlan, giver: Player, taker: Player, locked: set, type_cap: int,
    skip: int | None = None,
) -> list:
    """(slot, pos) pairs where ``giver`` plays outfield, ``taker`` sits and could
    take the position (picks + rotation-setting variety)."""
    taker_types = _position_types(plan, taker)
    out = []
    for s, slot in enumerate(plan.slots):
        if s in locked or s == skip or any(pl is taker for pl in slot.players):
            continue
        pos = next(
            (ps for ps, pl in slot.lineup.items() if pl is giver and ps != Position.GK), None,
        )
        if pos is None or not _eligible_for(taker, pos):
            continue
        if position_type(pos) not in taker_types and len(taker_types) >= type_cap:
            continue
        out.append((s, slot, pos))
    return out


def _cheapest_handover(
    plan: RotationPlan, config: GameConfig, a: Player, b: Player, outfield: list,
    locked: set, type_cap: int, excess_before: int, best: tuple | None,
) -> tuple | None:
    """Best (cost, [(slot, pos, new_player), ...]) moving one slot from a to b."""

    def try_moves(moves: list, best: tuple | None) -> tuple | None:
        old = [(slot, pos, slot.lineup[pos]) for slot, pos, _ in moves]
        for slot, pos, player in moves:
            slot.lineup[pos] = player
        cost = _mid_period_sub_excess(plan, config) - excess_before
        for slot, pos, player in old:
            slot.lineup[pos] = player
        if best is None or cost < best[0]:
            return (cost, moves)
        return best

    for _s, slot, pos in _handover_options(plan, a, b, locked, type_cap):
        best = try_moves([(slot, pos, b)], best)
        if best[0] <= 0:
            return best
    if best is not None:
        return best
    for c in outfield:
        if c is a or c is b:
            continue
        for s1, slot1, pos1 in _handover_options(plan, a, c, locked, type_cap):
            for _s2, slot2, pos2 in _handover_options(plan, c, b, locked, type_cap, skip=s1):
                best = try_moves([(slot1, pos1, c), (slot2, pos2, b)], best)
                if best[0] <= 0:
                    return best
    return best


def _bench_streaks(players: list, slots: list) -> dict:
    """Consecutive immediately-preceding slots each player has spent on the bench.

    Keyed by id(player). Counts back from the most recent slot and stops at the
    first slot the player appeared in, so it is the *current* unbroken run, not the
    longest one. Deliberately spans period boundaries: a run of 3 is just as unfair
    whether or not a break falls in the middle of it.
    """
    streaks: dict = {}
    for p in players:
        streak = 0
        for slot in reversed(slots):
            if any(sp is p for sp in slot.players):
                break
            streak += 1
        streaks[id(p)] = streak
    return streaks


def _eligible_outfield(
    players: list,
    gk_player: object,
    targets: dict,
    slot_counts: dict,
    remaining_gk: dict,
) -> list:
    """Return players eligible for outfield selection."""
    return [
        p for p in players
        if p is not gk_player
        and p.gk_status != GKTier.SPECIALIST
        and slot_counts[p] + remaining_gk.get(id(p), 0) < targets.get(p, 0)
    ]


def _select_outfield(
    candidates: list, targets: dict, slot_counts: dict, remaining_gk: dict,
    outfield_count: int, must_play: set | None = None, streaks: dict | None = None,
) -> list:
    """Select outfield players for a regular (period-start) slot.

    ``streaks`` (from ``_bench_streaks``) breaks ties *below* ``slot_counts``:
    among players who have had exactly the same amount of game time, the one who
    has been sitting longest goes on. Ranking by streak any higher than this was
    tried and rejected — it pushed 9-player squads from 14% to 79% of plans with
    an uneven playing-time spread. As a tiebreak it costs nothing: every player it
    reorders has the same slot count, so no one's total moves.
    """
    streaks = streaks or {}

    def sort_key(p: Player) -> tuple:
        must_play_bonus = 0 if (must_play and p in must_play) else 1
        outfield_budget = targets.get(p, 0) - slot_counts[p] - remaining_gk.get(id(p), 0)
        return (must_play_bonus, slot_counts[p], -streaks.get(id(p), 0), -outfield_budget)

    shuffled = list(candidates)
    random.shuffle(shuffled)
    selected = sorted(shuffled, key=sort_key)[:outfield_count]
    return selected


def _select_outfield_mid_period(
    all_players: list,
    gk_player: object,
    prev_slot: SlotAssignment,
    targets: dict,
    slot_counts: dict,
    remaining_gk: dict,
    outfield_count: int,
    mid_period_subs: int,
    must_play: set | None = None,
    streaks: dict | None = None,
) -> list:
    """Select outfield players for a mid-period slot (limited new players vs previous slot).

    Strategy:
    - Carry over as many outfield players as possible from the previous slot
    - Bring in at most mid_period_subs new players
    """
    prev_outfield = prev_slot.outfield_players

    def budget(p: Player) -> int:
        return targets.get(p, 0) - slot_counts[p] - remaining_gk.get(id(p), 0)

    # Sort prev outfield by budget descending — most remaining time = stay on
    shuffled_prev = list(prev_outfield)
    random.shuffle(shuffled_prev)
    carried_candidates = sorted(shuffled_prev, key=lambda p: -budget(p))

    # Carry players who still have budget remaining
    max_carry = outfield_count - 1  # at least 1 slot for potential new player
    carry_over = [p for p in carried_candidates if budget(p) > 0][:max_carry]

    prev_ids = {id(p) for p in prev_slot.players}
    carried_ids = {id(p) for p in carry_over}
    if gk_player is not None:
        carried_ids.add(id(gk_player))

    # New players from bench (not in the previous slot) with outfield budget
    bench_candidates = [
        p for p in all_players
        if id(p) not in prev_ids
        and id(p) not in carried_ids
        and p.gk_status != GKTier.SPECIALIST
        and (gk_player is None or id(p) != id(gk_player))
        and budget(p) > 0
    ]
    random.shuffle(bench_candidates)

    # Same tiebreak as _select_outfield: equal game time → longest sitter first.
    streak_of = (streaks or {})

    def bench_sort_key(p: Player) -> tuple:
        must_play_bonus = 0 if (must_play and p in must_play) else 1
        return (must_play_bonus, slot_counts[p], -streak_of.get(id(p), 0), -budget(p))

    bench_sorted = sorted(bench_candidates, key=bench_sort_key)
    slots_needed = outfield_count - len(carry_over)
    # Cap new players by mid-period sub limit
    max_new = min(slots_needed, mid_period_subs)
    new_players = bench_sorted[:max_new]

    # If we capped new players, fill remaining from carry-over
    if len(new_players) < slots_needed:
        extra_carry = [p for p in carried_candidates if budget(p) > 0 and p not in carry_over]
        carry_over += extra_carry[:slots_needed - len(new_players)]

    result = carry_over + new_players

    # If still short, pull remaining within-budget players from anywhere
    # (must_play players first, so the sub-limit cap above can't crowd them out)
    if len(result) < outfield_count:
        result_ids = {id(p) for p in result}
        if gk_player is not None:
            result_ids.add(id(gk_player))
        extras_in_budget = sorted(
            (
                p for p in all_players
                if id(p) not in result_ids
                and p.gk_status != GKTier.SPECIALIST
                and budget(p) > 0
            ),
            key=lambda p: 0 if (must_play and p in must_play) else 1,
        )
        result += extras_in_budget[:outfield_count - len(result)]

    # Last resort: prefer over-budget carry-overs (minimizes changes), then bench
    if len(result) < outfield_count:
        result_ids = {id(p) for p in result}
        if gk_player is not None:
            result_ids.add(id(gk_player))
        # First try carrying over more from previous slot (over-budget but fewer changes)
        over_budget_carry = [
            p for p in prev_outfield
            if id(p) not in result_ids and p.gk_status != GKTier.SPECIALIST
        ]
        result += over_budget_carry[:outfield_count - len(result)]

    if len(result) < outfield_count:
        result_ids = {id(p) for p in result}
        if gk_player is not None:
            result_ids.add(id(gk_player))
        over_budget_bench = [
            p for p in all_players
            if id(p) not in result_ids and p.gk_status != GKTier.SPECIALIST
        ]
        result += over_budget_bench[:outfield_count - len(result)]

    return result


def _assign_outfield_positions(
    slot: SlotAssignment,
    players: list,
    position_sets: dict,
    slot_counts: dict,
    config: GameConfig,
    rotation_intensity: int = 50,
) -> None:
    """Assign outfield positions to selected players.

    Uses a most-constrained-first ordering: the position type with fewest
    players who can fill it without a 3rd-position violation is assigned first.
    DEF restriction is enforced as a hard constraint throughout.
    """
    unassigned = list(players)
    assigned: dict = {}

    # Build position map dynamically from formation
    pos_keys = config.formation.outfield_positions()
    pos_enum = {key: Position(key) for key in pos_keys}

    # How many distinct outfield position types exist in this formation
    outfield_types = {position_type(k) for k in pos_keys}
    num_outfield_types = len(outfield_types)  # e.g. 3 for DEF/MID/FWD

    # rotation_intensity controls how many position types a player can accumulate:
    # 0 (specialist) → 1 type, 50 → ~2 types, 100 (all-rounder) → all types
    max_pos_types = max(1, round(1 + (num_outfield_types - 1) * rotation_intensity / 100))

    def free_candidates(pos_label: str, pool: list) -> list:
        """Players who can take pos_label without exceeding the position type limit."""
        norm = position_type(pos_label)
        return [
            p for p in pool
            if norm in position_sets[p] or len(position_sets[p]) < max_pos_types
        ]

    remaining = list(pos_enum.keys())
    while remaining and unassigned:
        def pool_for(lbl: str) -> list:
            # Filter by preferred_positions (soft — see fallback) and DEF restriction
            p = [
                x for x in unassigned
                if not (is_def_position(lbl) and x.def_restricted)
                and _can_play_position(x, lbl)
            ]
            # Fallback: if nobody's preferred_positions match, use anyone eligible
            if not p:
                p = [x for x in unassigned if not (is_def_position(lbl) and x.def_restricted)]
            return p if p else unassigned

        remaining.sort(key=lambda lbl: len(free_candidates(lbl, pool_for(lbl))))
        pos_label = remaining.pop(0)

        pool = pool_for(pos_label)
        player = _pick_for_position(
            pos_label, pool, position_sets, max_pos_types, rotation_intensity,
        )
        assigned[pos_enum[pos_label]] = player
        unassigned.remove(player)

    _repair_out_of_pick(assigned)

    for pos, player in assigned.items():
        slot.lineup[pos] = player
        position_sets[player].add(position_type(pos))
        slot_counts[player] += 1


def _repair_out_of_pick(assigned: dict) -> None:
    """Swap positions within one slot to put out-of-pick players back in a pick.

    The greedy most-constrained-first pass can strand a narrow picker: it fills
    the back line with play-anywhere players, then the DEF-only (or LB-only)
    player is the last one left for RM. Swapping labels within the slot never
    changes who plays, so time and sub counts are untouched. A swap is taken only
    when the mover lands in a pick and the other player doesn't leave one, so
    out-of-pick count strictly falls and the loop ends.
    """
    improved = True
    while improved:
        improved = False
        for pos_a, a in list(assigned.items()):
            if _can_play_position(a, pos_a):
                continue
            for pos_b, b in list(assigned.items()):
                if b is a or not _can_play_position(a, pos_b):
                    continue
                if is_def_position(pos_b) and a.def_restricted:
                    continue
                if is_def_position(pos_a) and b.def_restricted:
                    continue
                if not move_keeps_picks(b, pos_b, pos_a):
                    continue
                assigned[pos_a], assigned[pos_b] = b, a
                improved = True
                break
            if improved:
                break


def _can_play_position(player: Player, pos: str) -> bool:
    """Return True if a player's position picks cover this slot (band or granular).

    Players with empty preferred_positions can play anything (backward compat).
    """
    return picks_allow(player.preferred_positions, pos)


def _pick_for_position(
    pos_label: str, candidates: list, position_sets: dict,
    max_pos_types: int = 3, rotation_intensity: int = 50,
) -> Player:
    """Pick the best candidate for a position.

    Low rotation (specialist): prefer players whose best_position matches,
    then players who already play this position.
    High rotation (all-rounder): prefer players who HAVEN'T played this
    position yet, spreading experience across preferred positions.
    """
    norm_label = position_type(pos_label)

    if rotation_intensity < 40:
        # Low rotation: prefer best_position match, then already plays
        best_match = [
            p for p in candidates
            if p.best_position and picks_allow([p.best_position], pos_label)
        ]
        if best_match:
            return min(best_match, key=lambda p: len(position_sets[p]))

        already_plays = [p for p in candidates if norm_label in position_sets[p]]
        if already_plays:
            return min(already_plays, key=lambda p: len(position_sets[p]))
    else:
        # High rotation: prefer new experience
        new_experience = [
            p for p in candidates
            if norm_label not in position_sets[p] and len(position_sets[p]) < max_pos_types
        ]
        if new_experience:
            return min(new_experience, key=lambda p: len(position_sets[p]))

    # Fallback: anyone who can absorb without exceeding the type limit
    can_absorb = [p for p in candidates if len(position_sets[p]) < max_pos_types]
    if can_absorb:
        return min(can_absorb, key=lambda p: len(position_sets[p]))

    # Last resort
    return min(candidates, key=lambda p: len(position_sets[p]))
