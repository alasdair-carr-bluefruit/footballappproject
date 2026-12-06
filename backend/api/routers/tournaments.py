"""Tournament Mode API router.

Tournaments group multiple matches played on the same day. Each match reuses
the core Match / RotationPlan infrastructure, with the addition of:
- Cross-match minute tracking (time_balancer prior_slots)
- Guest players scoped to a single tournament (source_tournament_id on PlayerDB)
- Group + knockout stages
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete as sql_delete
from sqlmodel import Session, select

from backend.api.deps import (
    SquadAccess,
    authorship,
    editable_tournament,
    get_current_squad,
    get_squad_access,
    owned_tournament,
    plan_access,
    require,
)
from backend.api.routers.matches import OwnerBody, _pretty_date, resolve_new_owner
from backend.db.database import get_session
from backend.db.models import MatchDB, PlayerDB, SquadDB, TournamentDB
from backend.db.repositories import (
    available_ids_by_match,
    build_plan_response,
    delete_rotation,
    get_available_ids,
    get_players,
    get_position_overrides,
    goal_totals_by_match,
    match_counts_by_tournament,
    name_clash_message,
    plan_response_from_domain,
    player_name_clash,
    rotations_by_match,
)
from backend.db.repositories import (
    set_position_overrides as save_position_overrides,
)
from backend.models.game_config import MAX_SLOTS_PER_PERIOD, build_tournament_config
from backend.services import (
    analytics,
    match_service,
    notifications,
    spreadsheet_export,
    tournament_service,
)

router = APIRouter()


# ── Schemas ───────────────────────────────────────────────────────────────────

class TournamentCreate(BaseModel):
    name: str = "Tournament"
    date: str  # ISO date e.g. "2026-04-12"
    team_size: int = 5
    formation: str = "1-2-1"
    match_duration_mins: int = 10
    has_halftime: bool = False
    max_subs: int | None = Field(None, ge=1, le=11)  # mid-period sub cap; None = preset
    slots_per_period: int = Field(2, ge=1, le=MAX_SLOTS_PER_PERIOD)
    show_timer: int = 1  # 0=hide the match clock, 1=show
    fairness_value: int = 50  # 0=equal, 100=start strong
    rotation_intensity: int = 50
    share_gk: int = 1  # 1=specialist keeper rotates for equal time, 0=in goal all match


class TournamentRead(BaseModel):
    id: int
    name: str
    date: str
    team_size: int
    formation: str
    match_duration_mins: int
    has_halftime: bool
    max_subs: int | None = None
    slots_per_period: int = 2
    show_timer: int = 1
    fairness_value: int
    rotation_intensity: int
    share_gk: int = 1
    status: str
    match_count: int = 0
    # Authorship (assistant-created plans) — see matches.MatchRead.
    can_edit: bool = True
    created_by_name: str = ""
    created_by_me: bool = False
    created_by_account_id: int | None = None  # the plan owner (head's hand-over picker)
    reviewed: bool = False  # head coach's "Reviewed ✓" mark on an assistant's plans


class GuestPlayerCreate(BaseModel):
    name: str
    gk_status: str = "can_play"
    def_restricted: bool = False
    skill_rating: int = 3
    preferred_positions: list[str] = []
    best_position: str = ""
    shirt_number: int | None = None


class TournamentMatchCreate(BaseModel):
    opponent: str = ""
    stage: str = "group"  # "group" or "knockout"
    available_player_ids: list[int]  # required: coach must select players
    knockout_fairness_value: int | None = None  # override fairness for knockouts


# ── Helpers ───────────────────────────────────────────────────────────────────

def _tournament_read(
    t: TournamentDB, match_count: int = 0, author: dict[str, Any] | None = None,
) -> TournamentRead:
    return TournamentRead(
        **(author or {}),
        created_by_account_id=t.created_by_account_id,
        reviewed=bool(t.reviewed_at),
        id=t.id,  # type: ignore[arg-type]
        name=t.name,
        date=t.date,
        team_size=t.team_size,
        formation=t.formation,
        match_duration_mins=t.match_duration_mins,
        has_halftime=bool(t.has_halftime),
        max_subs=t.max_subs,
        slots_per_period=t.slots_per_period,
        show_timer=t.show_timer,
        fairness_value=t.fairness_value,
        rotation_intensity=t.rotation_intensity,
        share_gk=t.share_gk,
        status=t.status,
        match_count=match_count,
    )


def _match_response(
    m: MatchDB,
    slots: list[Any],
    warnings: list[str],
    removed_players: dict[str, int] | None = None,
) -> dict[str, Any]:
    """The rotation response for a tournament match — the SAME envelope the matches
    router returns (so the two flows can't drift), plus `removed_players`."""
    response = match_service.rotation_response(m, slots, warnings)
    response["removed_players"] = removed_players or {}
    return response


def _plans_changed(session: Session, t: TournamentDB, access: SquadAccess) -> None:
    """An assistant changed a tournament the head coach had marked reviewed → drop
    the mark (see matches.plan_changed). Commits."""
    if not access.can("edit_plan") and t.reviewed_at:
        t.reviewed_at = None
        session.add(t)
        session.commit()


# ── Tournament CRUD ───────────────────────────────────────────────────────────

@router.get("/", response_model=list[TournamentRead])
def list_tournaments(
    session: Session = Depends(get_session),
    access: SquadAccess = Depends(get_squad_access),
) -> list[TournamentRead]:
    squad = access.squad
    tournaments = list(
        session.exec(
            select(TournamentDB).where(TournamentDB.squad_id == squad.id)
            .order_by(TournamentDB.date.desc())  # type: ignore[arg-type]
        ).all()
    )
    counts = match_counts_by_tournament(
        session, {t.id for t in tournaments if t.id is not None}
    )

    author = authorship(session, access, (t.created_by_account_id for t in tournaments))
    return [
        _tournament_read(t, counts.get(t.id, 0), author(t.created_by_account_id))
        for t in tournaments
    ]


@router.post("/", response_model=TournamentRead, status_code=201)
def create_tournament(
    body: TournamentCreate,
    session: Session = Depends(get_session),
    access: SquadAccess = Depends(plan_access),
) -> TournamentRead:
    squad = access.squad
    # Validate formation
    try:
        build_tournament_config(
            body.team_size, body.formation, body.match_duration_mins,
            body.has_halftime, body.max_subs, body.slots_per_period,
        )
    except (ValueError, KeyError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    t = TournamentDB(
        squad_id=squad.id,
        name=body.name,
        date=body.date,
        team_size=body.team_size,
        formation=body.formation,
        match_duration_mins=body.match_duration_mins,
        has_halftime=1 if body.has_halftime else 0,
        max_subs=body.max_subs,
        slots_per_period=body.slots_per_period,
        show_timer=body.show_timer,
        fairness_value=body.fairness_value,
        rotation_intensity=body.rotation_intensity,
        share_gk=body.share_gk,
        created_by_account_id=access.account_id,
    )
    session.add(t)
    session.commit()
    session.refresh(t)
    return _tournament_read(
        t, 0, authorship(session, access, [t.created_by_account_id])(t.created_by_account_id)
    )


@router.get("/{tournament_id}")
def get_tournament(
    tournament_id: int,
    session: Session = Depends(get_session),
    access: SquadAccess = Depends(get_squad_access),
) -> dict[str, Any]:
    squad = access.squad
    show_skill = access.can("manage_squad")  # assistants don't see individual ratings
    t = owned_tournament(tournament_id, squad, session)

    matches = list(
        session.exec(
            select(MatchDB).where(MatchDB.tournament_id == tournament_id)
            .order_by(MatchDB.match_number)  # type: ignore[arg-type]
        ).all()
    )
    match_ids = {m.id for m in matches if m.id is not None}
    rotations = rotations_by_match(session, match_ids)
    goals = goal_totals_by_match(session, match_ids)
    availability = available_ids_by_match(session, match_ids)

    match_list = []
    for m in matches:
        assert m.id is not None
        r = rotations.get(m.id)
        # Team total = player goals + opposition own goals (both score for us).
        our_goals = (goals.get(m.id, 0) + m.own_goals) if r else 0
        available_ids = availability.get(m.id, [])
        match_list.append({
            "id": m.id,
            "match_number": m.match_number,
            "opponent": m.opponent,
            "stage": m.tournament_stage or "group",
            "status": m.status,
            "has_rotation": r is not None,
            "our_goals": our_goals,
            "opponent_goals": m.opponent_goals,
            "own_goals": m.own_goals,
            "available_player_ids": available_ids,
        })

    # Load players for this tournament (squad + guest players)
    squad_players = [
        p for p in get_players(session, squad.id)
        if p.source_tournament_id is None
    ]
    guest_players = list(
        session.exec(
            select(PlayerDB).where(PlayerDB.source_tournament_id == tournament_id)
        ).all()
    )

    def player_info(p: PlayerDB) -> dict:
        return {
            "id": p.id,
            "name": p.name,
            "skill_rating": p.skill_rating if show_skill else None,
            "gk_status": p.gk_status,
            "preferred_positions": (
                json.loads(p.preferred_positions) if p.preferred_positions else []
            ),
            "best_position": p.best_position or "",
            "shirt_number": p.shirt_number,
            "is_guest": p.source_tournament_id is not None,
        }

    position_overrides = get_position_overrides(t)

    return {
        "tournament": _tournament_read(
            t, len(matches),
            authorship(session, access, [t.created_by_account_id])(t.created_by_account_id),
        ),
        "matches": match_list,
        "squad_players": [player_info(p) for p in squad_players],
        "guest_players": [player_info(p) for p in guest_players],
        "position_overrides": position_overrides,
    }


# Static /stats/all and /export/all.xlsx are declared BEFORE the /{tournament_id}/…
# routes so the path parameter can never shadow them.
@router.get("/stats/all")
def get_all_tournament_stats(
    session: Session = Depends(get_session),
    squad: SquadDB = Depends(get_current_squad),
) -> dict[str, Any]:
    """Per-player stats aggregated across every tournament match (all tournaments)."""
    return analytics.all_tournament_stats(session, squad.id)


@router.get("/export/all.xlsx")
def export_all_tournaments_xlsx(
    session: Session = Depends(get_session),
    squad: SquadDB = Depends(get_current_squad),
) -> Response:
    """All-tournaments stats as a formatted .xlsx (no skill data)."""
    data, filename = spreadsheet_export.all_tournaments_workbook(session, squad.id)
    return Response(
        content=data,
        media_type=spreadsheet_export.XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/{tournament_id}/stats")
def get_tournament_stats(
    tournament_id: int,
    session: Session = Depends(get_session),
    squad: SquadDB = Depends(get_current_squad),
) -> dict[str, Any]:
    """Return per-player slot counts and goals aggregated across all tournament matches."""
    owned_tournament(tournament_id, squad, session)
    return analytics.tournament_stats(session, squad.id, tournament_id)


@router.get("/{tournament_id}/export.xlsx")
def export_tournament_xlsx(
    tournament_id: int,
    session: Session = Depends(get_session),
    squad: SquadDB = Depends(get_current_squad),
) -> Response:
    """Single-tournament stats as a formatted .xlsx (parity with the season export)."""
    owned_tournament(tournament_id, squad, session)
    data, filename = spreadsheet_export.tournament_workbook(session, squad.id, tournament_id)
    return Response(
        content=data,
        media_type=spreadsheet_export.XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


class TournamentUpdate(BaseModel):
    name: str | None = None
    date: str | None = None
    team_size: int | None = None
    formation: str | None = None
    match_duration_mins: int | None = None
    has_halftime: bool | None = None
    max_subs: int | None = Field(None, ge=1, le=11)
    slots_per_period: int | None = Field(None, ge=1, le=MAX_SLOTS_PER_PERIOD)
    show_timer: int | None = None
    fairness_value: int | None = None
    rotation_intensity: int | None = None
    share_gk: int | None = None


def _regenerate_planned_matches(session: Session, t: TournamentDB, squad: SquadDB) -> int:
    """Re-apply the tournament's settings to every *planned* match and regenerate
    its rotation, so a settings change (e.g. toggling half-time, the match length,
    or GK sharing) actually takes effect. Mirrors how ``add_tournament_match``
    builds a match. In-progress and completed matches are left untouched, as is any
    match without enough available players to re-fill.
    """
    all_players = get_players(session, squad.id)
    quarters, quarter_length_mins = tournament_service.derive_period_structure(t)
    position_overrides = get_position_overrides(t)
    planned = list(session.exec(
        select(MatchDB).where(
            MatchDB.tournament_id == t.id,
            MatchDB.status == "planned",
        ).order_by(MatchDB.match_number)  # type: ignore[arg-type]
    ).all())

    regenerated = 0
    for m in planned:
        players_db = [p for p in all_players if p.id in set(get_available_ids(session, m.id))]
        if position_overrides:
            players_db = tournament_service.apply_position_overrides(players_db, position_overrides)
        try:
            config = build_tournament_config(
                t.team_size, t.formation, quarters * quarter_length_mins,
                bool(t.has_halftime), t.max_subs, t.slots_per_period,
            )
        except (ValueError, KeyError):
            continue  # unresolvable config — leave this match as-is
        if len(players_db) < config.players_per_slot:
            continue  # not enough available players — leave this match intact

        fv, fairness = tournament_service.resolve_fairness(t, m.tournament_stage, None)
        m.quarters = quarters
        m.quarter_length_mins = quarter_length_mins
        m.team_size = t.team_size
        m.formation = t.formation
        m.show_timer = t.show_timer
        m.rotation_intensity = t.rotation_intensity
        m.share_gk = t.share_gk
        m.max_subs = t.max_subs
        m.slots_per_period = t.slots_per_period
        m.fairness = fairness
        m.fairness_value = fv
        session.add(m)
        session.commit()
        session.refresh(m)

        delete_rotation(session, m.id)
        session.commit()
        match_service.generate_and_save_rotation(session, m, players_db)
        regenerated += 1
    return regenerated


@router.put("/{tournament_id}", response_model=TournamentRead)
def update_tournament(
    tournament_id: int,
    body: TournamentUpdate,
    session: Session = Depends(get_session),
    access: SquadAccess = Depends(plan_access),
    t: TournamentDB = Depends(editable_tournament),
) -> TournamentRead:
    _plans_changed(session, t, access)
    squad = access.squad
    # Snapshot the fields that change a match's structure / rotation so we know
    # whether the already-created planned matches need regenerating afterwards.
    before = (
        t.match_duration_mins, t.has_halftime, t.team_size, t.formation,
        t.rotation_intensity, t.fairness_value, t.share_gk, t.max_subs, t.slots_per_period,
    )
    if body.name is not None:
        t.name = body.name
    if body.date is not None:
        t.date = body.date
    if body.team_size is not None:
        t.team_size = body.team_size
    if body.formation is not None:
        t.formation = body.formation
    if body.match_duration_mins is not None:
        t.match_duration_mins = body.match_duration_mins
    if body.has_halftime is not None:
        t.has_halftime = 1 if body.has_halftime else 0
    if body.max_subs is not None:
        t.max_subs = body.max_subs
    if body.slots_per_period is not None:
        t.slots_per_period = body.slots_per_period
    if body.show_timer is not None:
        t.show_timer = body.show_timer
    if body.fairness_value is not None:
        t.fairness_value = body.fairness_value
    if body.rotation_intensity is not None:
        t.rotation_intensity = body.rotation_intensity
    if body.share_gk is not None:
        t.share_gk = body.share_gk
    session.add(t)
    session.commit()
    session.refresh(t)

    after = (
        t.match_duration_mins, t.has_halftime, t.team_size, t.formation,
        t.rotation_intensity, t.fairness_value, t.share_gk, t.max_subs, t.slots_per_period,
    )
    if before != after:
        _regenerate_planned_matches(session, t, squad)

    count = match_counts_by_tournament(session, {tournament_id}).get(tournament_id, 0)
    return _tournament_read(
        t, count, authorship(session, access, [t.created_by_account_id])(t.created_by_account_id)
    )


class SetAvailablePlayersBody(BaseModel):
    available_player_ids: list[int]


@router.post("/{tournament_id}/set-available-players")
def set_available_players(
    tournament_id: int,
    body: SetAvailablePlayersBody,
    session: Session = Depends(get_session),
    access: SquadAccess = Depends(plan_access),
    t: TournamentDB = Depends(editable_tournament),
) -> dict[str, Any]:
    """Update the available player list for all planned matches and regenerate their rotations."""
    _plans_changed(session, t, access)
    squad = access.squad

    all_players = get_players(session, squad.id)
    available_ids = set(body.available_player_ids)
    players_db = [p for p in all_players if p.id in available_ids]
    position_overrides = get_position_overrides(t)
    if position_overrides:
        players_db = tournament_service.apply_position_overrides(players_db, position_overrides)

    quarters, quarter_length_mins = tournament_service.derive_period_structure(t)
    total_duration = quarters * quarter_length_mins
    try:
        config = build_tournament_config(
            t.team_size, t.formation, total_duration, bool(t.has_halftime), t.max_subs,
            t.slots_per_period,
        )
    except (ValueError, KeyError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    if len(players_db) < config.players_per_slot:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Need at least {config.players_per_slot} players "
                f"for {t.team_size}v{t.team_size}"
            ),
        )

    planned_matches = list(session.exec(
        select(MatchDB).where(
            MatchDB.tournament_id == tournament_id,
            MatchDB.status == "planned",
        ).order_by(MatchDB.match_number)  # type: ignore[arg-type]
    ).all())

    for db_match in planned_matches:
        # Delete existing rotation plan before regenerating
        delete_rotation(session, db_match.id)
        session.commit()
        match_service.generate_and_save_rotation(session, db_match, players_db)

    return {"updated": len(planned_matches)}


class TournamentWithdrawBody(BaseModel):
    player_id: int
    preview: bool = False
    add: bool = False  # True = add back ("they've turned up after all")


@router.post("/{tournament_id}/withdraw-player")
def withdraw_player_from_tournament(
    tournament_id: int,
    body: TournamentWithdrawBody,
    session: Session = Depends(get_session),
    access: SquadAccess = Depends(plan_access),
    t: TournamentDB = Depends(editable_tournament),
) -> dict[str, Any]:
    """Out (or back) for the rest of the tournament: the minimal-change withdrawal
    / add-back applied to every match that hasn't kicked off. Matches already
    under way are left alone (use Injured / Remove there)."""
    try:
        results = match_service.repair_tournament(
            session, tournament_id, body.player_id, add=body.add, save=not body.preview,
        )
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err
    if not results:
        raise HTTPException(
            status_code=400,
            detail="No matches still to play need changing for that player",
        )
    if not body.preview:
        _plans_changed(session, t, access)

    matches = []
    for m, result, id_to_player in results:
        plan = (
            plan_response_from_domain(result.plan, id_to_player) if body.preview
            else build_plan_response(session, m.id, id_to_player)
        )
        response = match_service.rotation_response(m, plan["slots"], plan["warnings"])
        response["changes"] = result.changes
        response["fairness_warnings"] = result.fairness
        matches.append(response)
    return {"preview": body.preview, "matches": matches}


class SetPositionOverridesBody(BaseModel):
    overrides: dict  # { "player_id": ["DEF", "MID"] }


@router.post("/{tournament_id}/set-position-overrides")
def set_position_overrides(
    tournament_id: int,
    body: SetPositionOverridesBody,
    session: Session = Depends(get_session),
    access: SquadAccess = Depends(plan_access),
    t: TournamentDB = Depends(editable_tournament),
) -> dict[str, Any]:
    """Store tournament-scoped position overrides for players.

    Overrides are applied during rotation generation for all matches in this
    tournament. They do not modify the player's permanent squad profile.
    """
    _plans_changed(session, t, access)
    save_position_overrides(session, t, body.overrides)
    return {"overrides": body.overrides}


class MatchOpponentUpdate(BaseModel):
    opponent: str


@router.patch("/{tournament_id}/matches/{match_id}/opponent")
def update_match_opponent(
    tournament_id: int,
    match_id: int,
    body: MatchOpponentUpdate,
    session: Session = Depends(get_session),
    access: SquadAccess = Depends(plan_access),
    _t: TournamentDB = Depends(editable_tournament),
) -> dict[str, Any]:
    """Update the opponent name for a tournament match."""
    m = session.get(MatchDB, match_id)
    if not m or m.tournament_id != tournament_id:
        raise HTTPException(status_code=404, detail="Match not found in this tournament")
    m.opponent = body.opponent
    session.add(m)
    session.commit()
    return {"id": m.id, "opponent": m.opponent}


@router.delete("/{tournament_id}", status_code=204)
def delete_tournament(
    tournament_id: int,
    session: Session = Depends(get_session),
    access: SquadAccess = Depends(plan_access),
    _t: TournamentDB = Depends(editable_tournament),
) -> None:

    # Explicit ordered DELETEs — bypasses ORM flush ordering issues with PostgreSQL FKs
    match_ids = [
        m.id
        for m in session.exec(
            select(MatchDB).where(MatchDB.tournament_id == tournament_id)
        ).all()
    ]
    if match_ids:
        for mid in match_ids:
            delete_rotation(session, mid)
        session.execute(sql_delete(MatchDB).where(MatchDB.tournament_id == tournament_id))
    session.execute(sql_delete(PlayerDB).where(PlayerDB.source_tournament_id == tournament_id))
    session.execute(sql_delete(TournamentDB).where(TournamentDB.id == tournament_id))
    session.commit()


# ── Guest players ─────────────────────────────────────────────────────────────

@router.post("/{tournament_id}/players", status_code=201)
def add_guest_player(
    tournament_id: int,
    body: GuestPlayerCreate,
    session: Session = Depends(get_session),
    access: SquadAccess = Depends(plan_access),
    _t: TournamentDB = Depends(editable_tournament),
) -> dict[str, Any]:
    """Add a temporary player to this tournament. Open to whoever runs the tournament
    (so an assistant can add the kid who turns up on the day) — but an assistant
    doesn't see or set skill ratings, so theirs get the default."""
    squad = access.squad
    show_skill = access.can("manage_squad")
    if not show_skill:
        body.skill_rating = GuestPlayerCreate.model_fields["skill_rating"].default

    # Check for name collision (across all players in this squad including guests)
    body.name = body.name.strip()
    clash = player_name_clash(session, squad.id, body.name)  # type: ignore[arg-type]
    if clash:
        raise HTTPException(status_code=422, detail=name_clash_message(clash, body.name))

    p = PlayerDB(
        squad_id=squad.id,
        name=body.name,
        gk_status=body.gk_status,
        def_restricted=body.def_restricted,
        skill_rating=body.skill_rating,
        preferred_positions=json.dumps(body.preferred_positions),
        best_position=body.best_position,
        shirt_number=body.shirt_number,
        source_tournament_id=tournament_id,
    )
    session.add(p)
    session.commit()
    session.refresh(p)
    return {
        "id": p.id,
        "name": p.name,
        "skill_rating": p.skill_rating if show_skill else None,
        "gk_status": p.gk_status,
        "preferred_positions": body.preferred_positions,
        "best_position": p.best_position,
        "shirt_number": p.shirt_number,
        "is_guest": True,
    }


@router.delete("/{tournament_id}/players/{player_id}", status_code=204)
def remove_guest_player(
    tournament_id: int,
    player_id: int,
    session: Session = Depends(get_session),
    access: SquadAccess = Depends(plan_access),
    _t: TournamentDB = Depends(editable_tournament),
) -> None:
    squad = access.squad
    p = session.get(PlayerDB, player_id)
    if not p or p.source_tournament_id != tournament_id or p.squad_id != squad.id:
        raise HTTPException(status_code=404, detail="Guest player not found in this tournament")
    session.delete(p)
    session.commit()


# ── Tournament matches ────────────────────────────────────────────────────────

def _resolve_tournament_players(
    session: Session, t: TournamentDB, squad: SquadDB, available_player_ids: list[int],
) -> tuple[list[PlayerDB], Any]:
    """Load + position-override the available players and build the game config.

    Shared by the single- and batch-match endpoints so both validate identically.
    Raises HTTPException (422/400) on a bad config or too few players.
    """
    all_players = get_players(session, squad.id)
    available_ids = set(available_player_ids)
    players_db = [p for p in all_players if p.id in available_ids]
    position_overrides = get_position_overrides(t)
    if position_overrides:
        players_db = tournament_service.apply_position_overrides(players_db, position_overrides)

    quarters, quarter_length_mins = tournament_service.derive_period_structure(t)
    total_duration = quarters * quarter_length_mins
    try:
        config = build_tournament_config(
            t.team_size, t.formation, total_duration, bool(t.has_halftime), t.max_subs,
            t.slots_per_period,
        )
    except (ValueError, KeyError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    if len(players_db) < config.players_per_slot:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Need at least {config.players_per_slot} players "
                f"for {t.team_size}v{t.team_size}"
            ),
        )
    return players_db, config


def _create_and_generate_match(
    session: Session,
    t: TournamentDB,
    squad: SquadDB,
    players_db: list[PlayerDB],
    *,
    opponent: str,
    stage: str,
    knockout_fairness_value: int | None,
) -> dict[str, Any]:
    """Create one tournament match row and generate + save its rotation.

    Committing before generation means the next match in a batch sees this one's
    slots for cross-match fairness (``prior_slots``) — identical to the old
    one-request-per-match flow, just without the network round-trips.
    """
    quarters, quarter_length_mins = tournament_service.derive_period_structure(t)
    fv, fairness = tournament_service.resolve_fairness(t, stage, knockout_fairness_value)

    # Auto-assign match_number from the current match count (grows as a batch runs)
    existing_count = len(list(session.exec(
        select(MatchDB).where(MatchDB.tournament_id == t.id)
    ).all()))
    match_number = existing_count + 1

    db_match = MatchDB(
        squad_id=squad.id,
        date=t.date,
        opponent=opponent,
        quarters=quarters,
        quarter_length_mins=quarter_length_mins,
        team_size=t.team_size,
        formation=t.formation,
        show_timer=t.show_timer,
        fairness=fairness,
        fairness_value=fv,
        rotation_intensity=t.rotation_intensity,
        share_gk=t.share_gk,
        max_subs=t.max_subs,
        slots_per_period=t.slots_per_period,
        home_away="home",
        tournament_id=t.id,
        tournament_stage=stage,
        match_number=match_number,
        # The tournament's creator owns its matches (whoever adds them — only the
        # creator or the head coach can), so edit/run rights stay with one plan owner.
        created_by_account_id=t.created_by_account_id,
    )
    session.add(db_match)
    session.commit()
    session.refresh(db_match)

    match_service.generate_and_save_rotation(session, db_match, players_db)

    id_to_player = {p.id: p for p in players_db if p.id is not None}
    plan_data = build_plan_response(session, db_match.id, id_to_player)
    return _match_response(db_match, plan_data["slots"], plan_data["warnings"])


@router.post("/{tournament_id}/matches")
def add_tournament_match(
    tournament_id: int,
    body: TournamentMatchCreate,
    session: Session = Depends(get_session),
    access: SquadAccess = Depends(plan_access),
    t: TournamentDB = Depends(editable_tournament),
) -> dict[str, Any]:
    """Create a match for this tournament and immediately generate its rotation."""
    _plans_changed(session, t, access)
    squad = access.squad
    players_db, _ = _resolve_tournament_players(session, t, squad, body.available_player_ids)
    return _create_and_generate_match(
        session, t, squad, players_db,
        opponent=body.opponent,
        stage=body.stage,
        knockout_fairness_value=body.knockout_fairness_value,
    )


class TournamentMatchBatchCreate(BaseModel):
    count: int                         # how many group matches to create
    available_player_ids: list[int]    # required: coach must select players
    stage: str = "group"


@router.post("/{tournament_id}/matches/batch")
def add_tournament_matches_batch(
    tournament_id: int,
    body: TournamentMatchBatchCreate,
    background: BackgroundTasks,
    session: Session = Depends(get_session),
    access: SquadAccess = Depends(plan_access),
    t: TournamentDB = Depends(editable_tournament),
) -> dict[str, Any]:
    """Create + generate several matches in one request.

    Replaces the frontend's one-HTTP-request-per-match loop: the same ordered,
    prior-slot-aware generation runs server-side, so a whole tournament is set up
    in a single round-trip instead of N. Players/config are validated once up
    front so a bad request can't leave orphan match rows behind.
    """
    _plans_changed(session, t, access)
    squad = access.squad
    if body.count < 1 or body.count > 30:
        raise HTTPException(status_code=422, detail="count must be between 1 and 30")

    first_matches = not match_counts_by_tournament(session, {tournament_id})
    # Validate once — every match in the batch shares these players + config.
    players_db, _ = _resolve_tournament_players(session, t, squad, body.available_player_ids)

    matches = []
    for _ in range(body.count):
        # Opponent auto-named "Match N" from the running match number (parity with
        # the previous per-match frontend naming).
        match_number = len(list(session.exec(
            select(MatchDB).where(MatchDB.tournament_id == tournament_id)
        ).all())) + 1
        matches.append(_create_and_generate_match(
            session, t, squad, players_db,
            opponent=f"Match {match_number}",
            stage=body.stage,
            knockout_fairness_value=None,
        ))
    if first_matches and not access.can("edit_plan"):
        notifications.assistant_made_plan(
            background, session, squad, access.account,
            what=f"for {t.name} on {_pretty_date(t.date)}",
        )
    return {"matches": matches, "count": len(matches)}


# ── Head-coach actions on a tournament's plans: review mark + hand-over ───────────
class ReviewBody(BaseModel):
    reviewed: bool = True


@router.post("/{tournament_id}/review")
def review_tournament(
    tournament_id: int,
    body: ReviewBody,
    session: Session = Depends(get_session),
    squad: SquadDB = Depends(require("edit_plan")),
) -> dict[str, Any]:
    """The head coach's "Reviewed ✓" mark on a tournament's plans (a mark, not a gate)."""
    t = owned_tournament(tournament_id, squad, session)
    t.reviewed_at = datetime.now(UTC).isoformat() if body.reviewed else None
    session.add(t)
    session.commit()
    return {"reviewed": bool(t.reviewed_at)}


@router.put("/{tournament_id}/owner", response_model=TournamentRead)
def set_tournament_owner(
    tournament_id: int,
    body: OwnerBody,
    background: BackgroundTasks,
    session: Session = Depends(get_session),
    access: SquadAccess = Depends(get_squad_access),
    squad: SquadDB = Depends(require("edit_plan")),
) -> TournamentRead:
    """The head coach hands a tournament — and every match in it — to an assistant,
    or takes it back."""
    t = owned_tournament(tournament_id, squad, session)
    matches = list(
        session.exec(select(MatchDB).where(MatchDB.tournament_id == tournament_id)).all()
    )
    if any(m.status == "in_progress" for m in matches):
        raise HTTPException(status_code=400, detail="Finish the match in progress first")
    owner = resolve_new_owner(session, squad, body.account_id)
    new_id = owner.id if owner else None
    changed = new_id != t.created_by_account_id
    t.created_by_account_id = new_id
    if changed:
        t.reviewed_at = None
    session.add(t)
    for m in matches:
        m.created_by_account_id = new_id
        session.add(m)
    session.commit()
    session.refresh(t)
    if changed and owner is not None:
        notifications.plan_handed_over(
            background, squad, access.account, owner,
            what=f"for {t.name} on {_pretty_date(t.date)}",
        )
    return _tournament_read(
        t, len(matches),
        authorship(session, access, [t.created_by_account_id])(t.created_by_account_id),
    )
