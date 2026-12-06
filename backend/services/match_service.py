"""Match rotation orchestration (Phase C.5).

The mechanics here are shared by both season matches and tournament matches —
the only difference is the game config and the cross-match inputs (prior slots
and the must-play floor), both keyed off ``db_match.tournament_id``. Tournament
*setup* (period structure, fairness, guests, position overrides) lives in
``tournament_service``; this module is purely about generating, adjusting and
reconstructing a single match's rotation.
"""
from __future__ import annotations

from typing import Any

from sqlmodel import Session, select

from backend.algorithm.rotation_engine import (
    _fairness_value_for,
    _is_equal_time,
    _resolve_config,
    adjust_rotation,
    generate_rotation,
)
from backend.algorithm.withdraw import WithdrawResult, add_back_player, withdraw_player
from backend.db.models import MatchDB, PlayerDB
from backend.db.repositories import (
    get_available_ids,
    get_must_play_players,
    get_plan_slots,
    get_players,
    get_prior_tournament_slots,
    match_db_to_domain,
    save_rotation,
    set_available_ids,
    squad_uses_granular,
)
from backend.models.game_config import (
    GameConfig,
    build_tournament_config,
    season_config,
)
from backend.models.match import Match, Squad
from backend.models.player import GKTier
from backend.models.rotation import Position, RotationPlan, SlotAssignment
from backend.services import matchday

# ── Game config ────────────────────────────────────────────────────────────────
#
# ``season_config`` / ``build_tournament_config`` live in ``models.game_config`` so
# both this service and ``db.repositories.match_db_to_domain`` resolve a match's
# period structure through the same code (the generation path and the response
# path must never disagree on ``total_slots``/``period_label``).


def build_match_config(m: MatchDB) -> GameConfig:
    """Return the GameConfig for a match — tournament or season.

    May raise ``KeyError``/``ValueError`` for an unknown team-size/formation
    combo; callers translate that to an HTTP 422.
    """
    if m.tournament_id:
        total_duration = m.quarters * m.quarter_length_mins
        return build_tournament_config(
            m.team_size, m.formation, total_duration, m.quarters > 1, m.max_subs,
            m.slots_per_period,
        )
    return season_config(
        m.team_size, m.formation, m.quarters, m.quarter_length_mins,
        slots_per_period=m.slots_per_period, mid_period_subs=m.max_subs,
    )


def rotation_response(
    m: MatchDB, slots: list[Any], warnings: list[str], can_edit: bool = True,
) -> dict[str, Any]:
    """The `{match, slots, warnings}` envelope every rotation endpoint returns — season
    and tournament alike. One builder on purpose: the tournament router used to keep its
    own copy, which had silently fallen behind (no `hide_score` / `show_timer`)."""
    try:
        cfg = build_match_config(m)
        period_label = cfg.period_label
        mid_period_subs = cfg.mid_period_subs
    except Exception:
        period_label = "Period" if m.tournament_id else "Quarter"
        mid_period_subs = None
    return {
        "match": {
            "id": m.id,
            "date": m.date,
            "opponent": m.opponent,
            "team_size": m.team_size,
            "formation": m.formation,
            "fairness": m.fairness,
            # Needed by the review screen: the game-time-gap flag widens its
            # threshold and softens its wording as the coach moves the slider
            # towards competitive (see validator.slot_spread_tolerance).
            "fairness_value": m.fairness_value,
            "rotation_intensity": m.rotation_intensity,
            "share_gk": m.share_gk,
            "period_label": period_label,
            # Slots each period splits into (1–4) — the frontend groups the plan,
            # labels slots and shows "M min each" from this. Never assume 2.
            "slots_per_period": m.slots_per_period,
            "quarters": m.quarters,
            "quarter_length_mins": m.quarter_length_mins,
            "mid_period_subs": mid_period_subs,
            "max_subs": m.max_subs,
            "home_away": m.home_away,
            "opponent_goals": m.opponent_goals,
            "own_goals": m.own_goals,  # opposition own goals (count for us, no named scorer)
            "hide_score": m.hide_score,
            "status": m.status,
            "current_slot": m.current_slot,
            "show_timer": m.show_timer,
            "tournament_id": m.tournament_id,
            "tournament_stage": m.tournament_stage or "",
            "match_number": m.match_number,
            # Write routes only ever answer someone who passed `editable_match`, so
            # True is right there; GET passes the caller's real answer.
            "can_edit": can_edit,
            "reviewed": bool(m.reviewed_at),
            # Server-side match clock ({running, elapsed_ms} as of now; None = none).
            "timer": matchday.timer_info(m),
        },
        "slots": slots,
        "warnings": warnings,
    }


# ── Cross-match (tournament) inputs ──────────────────────────────────────────────

def _prior_slots_map(
    session: Session, m: MatchDB, players_db: list[PlayerDB], squad: Squad,
) -> dict | None:
    """Map cumulative prior-match slot counts onto domain players (tournament only)."""
    prior_by_name = get_prior_tournament_slots(session, m.tournament_id, m.id, players_db)
    if not prior_by_name:
        return None
    player_name_map = {p.name: p for p in squad.available}
    return {
        player_name_map[name]: count
        for name, count in prior_by_name.items()
        if name in player_name_map
    }


def _must_play(
    session: Session, m: MatchDB, players_db: list[PlayerDB], squad: Squad,
) -> set | None:
    """Players who sat out the whole previous tournament match (consecutive sit-out floor)."""
    return get_must_play_players(
        session, m.tournament_id, m.match_number, players_db, squad.available,
    )


def _specialist_gk_max_slots(
    m: MatchDB, squad: Squad, prior_slots: dict | None, this_match_player_slots: int,
) -> int | None:
    """Cross-match goal-slot budget for a specialist keeper (tournament only).

    A specialist never plays outfield, so without a cap they'd be in goal for
    every match of the day and pile up far more time than the rest of the squad.
    This spreads their goal time so their running total tracks everyone's fair
    share: at each match we top the keeper up to the squad's fair share *so far*
    (slots played by everyone through this match ÷ squad size). A partial deficit
    rounds up to one full goal period (goal is assigned in whole periods), so the
    keeper always gets at least their share and never sits two matches running.
    Applied by the GK selector only when GK sharing is on; ignored otherwise.

    Returns ``None`` when this isn't a tournament match or there's no specialist.
    Reactive (looks only at matches already played), so it's correct even though
    tournament matches are generated one at a time as they're added.
    """
    if not m.tournament_id:
        return None
    specialist = next(
        (p for p in squad.available if p.gk_status == GKTier.SPECIALIST), None
    )
    if specialist is None:
        return None
    num_players = len(squad.available)
    if num_players == 0:
        return None
    prior_total = int(sum(prior_slots.values())) if prior_slots else 0
    fair_share_so_far = (prior_total + this_match_player_slots) // num_players
    spec_prior = int(prior_slots.get(specialist, 0)) if prior_slots else 0
    deficit = max(0, fair_share_so_far - spec_prior)
    # Goal is assigned in whole periods; round a partial deficit up to a full one.
    spp = build_match_config(m).slots_per_period
    spec_periods = -(-deficit // spp)
    return spec_periods * spp


# ── Rotation generation / adjustment ─────────────────────────────────────────────

def generate_and_save_rotation(
    session: Session, m: MatchDB, players_db: list[PlayerDB],
) -> None:
    """Generate a fresh rotation for a match and persist it (plan + availability).

    For tournament matches this also feeds cross-match cumulative fairness
    (prior slots) and the consecutive sit-out floor (must-play players).
    """
    match, squad = match_db_to_domain(
        m, players_db, granular=squad_uses_granular(session, m.squad_id),
    )

    prior_slots = None
    must_play = None
    specialist_gk_max = None
    if m.tournament_id:
        prior_slots = _prior_slots_map(session, m, players_db, squad)
        must_play = _must_play(session, m, players_db, squad)
        cfg = build_match_config(m)
        specialist_gk_max = _specialist_gk_max_slots(
            m, squad, prior_slots, cfg.total_slots * cfg.players_per_slot,
        )

    plan = generate_rotation(
        squad, match,
        prior_slots=prior_slots,
        previous_match_zero_slot_players=must_play,
        specialist_gk_max_slots=specialist_gk_max,
    )
    save_rotation(session, m.id, plan, players_db)
    set_available_ids(session, m.id, [p.id for p in players_db])


def reconstruct_plan(
    session: Session,
    match_id: int,
    squad: Squad,
    id_to_player: dict[int, PlayerDB],
    *,
    lock_before: int | None = None,
    extra_locked: list[int] | None = None,
) -> RotationPlan:
    """Rebuild the stored plan as domain objects, marking the right slots locked.

    ``lock_before`` locks every slot with index < the value (used by
    remove/reinstate to freeze already-played slots); ``extra_locked`` locks a
    specific set of slot indices (used by manual adjust).
    """
    extra = set(extra_locked or [])
    player_by_name = {p.name: p for p in squad.available}
    slots = []
    for sd in get_plan_slots(session, match_id):
        slot = SlotAssignment(slot_index=sd["slot_index"])
        for pos_key, pid in sd["lineup"].items():
            db_p = id_to_player.get(pid)
            if db_p and db_p.name in player_by_name:
                slot.lineup[Position(pos_key)] = player_by_name[db_p.name]
        if lock_before is not None and sd["slot_index"] < lock_before:
            slot.locked = True
        if sd["slot_index"] in extra:
            slot.locked = True
        slots.append(slot)
    return RotationPlan(slots=slots)


def adjust_and_save(
    session: Session,
    m: MatchDB,
    current_plan: RotationPlan,
    edits_by_name: dict[int, dict[str, str]],
    players_db: list[PlayerDB],
    squad: Squad,
    match: Match,
) -> tuple[RotationPlan, list[str]]:
    """Apply manual edits, re-generate unlocked slots, and persist the result.

    Returns the new plan and any fairness warnings the adjustment produced.
    """
    must_play = _must_play(session, m, players_db, squad) if m.tournament_id else None
    new_plan, fairness_warnings = adjust_rotation(
        current_plan, edits_by_name, squad, match,
        previous_match_zero_slot_players=must_play,
    )
    save_rotation(session, m.id, new_plan, players_db)
    return new_plan, fairness_warnings


def addable_players(session: Session, m: MatchDB) -> list[PlayerDB]:
    """Squad players (and this tournament's guests) not in the match: the ones a
    coach can add back."""
    avail = set(get_available_ids(session, m.id))
    return sorted(
        (
            p for p in get_players(session, m.squad_id)
            if p.id not in avail
            and p.source_tournament_id in (None, m.tournament_id)
        ),
        key=lambda p: p.name.lower(),
    )


def withdraw_from_plan(
    session: Session, m: MatchDB, player_id: int, *, save: bool,
    prior_delta: dict[str, int] | None = None,
) -> tuple[WithdrawResult, dict[int, PlayerDB]]:
    """Late withdrawal: take one player out of a planned match with the fewest
    changes (see ``algorithm.withdraw``). Every other assignment — including the
    coach's tinkering — stays put.

    ``save=False`` is the preview the coach confirms; ``save=True`` persists the
    repaired plan and drops the player from the match's available set. Returns
    the result and the id → PlayerDB map of the players in the match afterwards.
    ``prior_delta`` adjusts the tournament's cross-match counts for other matches
    changed (but not saved) in the same preview. Raises ``ValueError`` if the
    player isn't in this match.
    """
    return _repair(session, m, player_id, add=False, save=save, prior_delta=prior_delta)


def add_back_to_plan(
    session: Session, m: MatchDB, player_id: int, *, save: bool,
) -> tuple[WithdrawResult, dict[int, PlayerDB]]:
    """The reverse of ``withdraw_from_plan``: put a player (back) into a planned
    match with the fewest changes. Raises ``ValueError`` if they're already in
    it or aren't in this squad."""
    return _repair(session, m, player_id, add=True, save=save)


def _repair(
    session: Session, m: MatchDB, player_id: int, *, add: bool, save: bool,
    prior_delta: dict[str, int] | None = None,
) -> tuple[WithdrawResult, dict[int, PlayerDB]]:
    all_players = get_players(session, m.squad_id)
    avail_ids = set(get_available_ids(session, m.id) or [p.id for p in all_players])
    if add:
        if player_id in avail_ids:
            raise ValueError("That player is already in this match")
        if player_id not in {p.id for p in addable_players(session, m)}:
            raise ValueError("That player isn't in this squad")
        after_ids = avail_ids | {player_id}
    else:
        if player_id not in avail_ids:
            raise ValueError("That player isn't in this match")
        after_ids = avail_ids - {player_id}

    # Domain players for everyone involved; the plan is rebuilt from the ones
    # currently in the match.
    involved = [p for p in all_players if p.id in avail_ids | {player_id}]
    id_to_player = {p.id: p for p in involved if p.id is not None}
    match, squad = match_db_to_domain(
        m, involved, granular=squad_uses_granular(session, m.squad_id),
    )
    plan = reconstruct_plan(session, m.id, squad, id_to_player)
    player = next(p for p in squad.available if p.name == id_to_player[player_id].name)
    after = [p for p in squad.available if p is not player] if not add else list(squad.available)
    players_after_db = [p for p in involved if p.id in after_ids]

    must_play = None
    prior_slots = None
    if m.tournament_id:
        must_play = _must_play(session, m, players_after_db, squad)
        if must_play and not add:
            must_play = {p for p in must_play if p is not player}
        prior_slots = _prior_slots_map(session, m, players_after_db, squad) or {}
        for p in after:
            prior_slots[p] = prior_slots.get(p, 0) + (prior_delta or {}).get(p.name, 0)

    fairness_value = _fairness_value_for(match)
    kwargs = dict(
        fairness_value=fairness_value,
        equal_time=_is_equal_time(match, fairness_value),
        share_gk=bool(match.share_gk),
        granular=match.granular_positions,
        previous_match_zero_slot_players=must_play,
    )
    config = _resolve_config(match)
    if add:
        result = add_back_player(  # type: ignore[arg-type]
            plan, player, after, config, prior_slots=prior_slots, **kwargs,
        )
    else:
        result = withdraw_player(  # type: ignore[arg-type]
            plan, player, after, config, prior_slots=prior_slots, **kwargs,
        )

    kept = {pid: p for pid, p in id_to_player.items() if pid in after_ids}
    if save:
        save_rotation(session, m.id, result.plan, list(kept.values()))
        set_available_ids(session, m.id, list(kept))
    return result, kept


def planned_tournament_matches(session: Session, tournament_id: int) -> list[MatchDB]:
    """Matches in a tournament that haven't kicked off, in playing order."""
    return list(session.exec(
        select(MatchDB).where(
            MatchDB.tournament_id == tournament_id,
            MatchDB.status == "planned",
        ).order_by(MatchDB.match_number)  # type: ignore[arg-type]
    ).all())


def repair_tournament(
    session: Session, tournament_id: int, player_id: int, *, add: bool, save: bool,
) -> list[tuple[MatchDB, WithdrawResult, dict[int, PlayerDB]]]:
    """Withdraw (or add back) a player across every not-yet-started match of a
    tournament that has a plan. Matches they're already out of (or in) are
    skipped. In a preview, each match's slot changes feed the next match's
    cross-match counts, so the preview is exactly what saving produces."""
    out = []
    delta: dict[str, int] = {}
    for m in planned_tournament_matches(session, tournament_id):
        if not get_plan_slots(session, m.id):
            continue
        avail = set(get_available_ids(session, m.id))
        if (player_id in avail) == add:
            continue
        result, kept = _repair(
            session, m, player_id, add=add, save=save, prior_delta=None if save else delta,
        )
        for f in result.fairness:
            delta[f["player"]] = delta.get(f["player"], 0) + f["diff"]
        out.append((m, result, kept))
    return out
