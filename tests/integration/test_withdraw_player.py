"""Late withdrawal (POST /matches/{id}/withdraw-player): a player drops out of a
planned, tinkered match on the morning — only the spots they held change."""

import pytest
from fastapi.testclient import TestClient

from tests.integration.test_matches import SQUAD_10
from tests.integration.test_tournaments import TOURNAMENT_BASE

pytestmark = pytest.mark.integration


@pytest.fixture()
def ids(client: TestClient) -> dict[str, int]:
    for p in SQUAD_10:
        client.post("/api/squad/players", json=p)
    return {p["name"]: p["id"] for p in client.get("/api/squad/players").json()}


def _lineups(slots: list) -> list[dict[str, str]]:
    return [{pos: p["name"] for pos, p in s["lineup"].items()} for s in slots]


def _planned_match(client: TestClient) -> tuple[int, list]:
    mid = client.post("/api/matches/", json={"date": "2026-03-25", "opponent": "Rovers"}).json()["id"]
    slots = client.post(f"/api/matches/{mid}/rotation").json()["slots"]
    return mid, slots


def _outfielder(slots: list) -> tuple[str, int]:
    pos, p = next((k, v) for k, v in slots[0]["lineup"].items() if k != "GK")
    return p["name"], p["id"]


def _check_minimal(before: list, after: list, changes: list, gone: str) -> None:
    touched = {(c["slot_index"], c["position"]) for c in changes}
    for i, (b, a) in enumerate(zip(before, after)):
        assert gone not in a.values()
        assert len(a) == len(b)
        for pos, name in b.items():
            if (i, pos) not in touched:
                assert a[pos] == name


def test_preview_changes_nothing(client: TestClient, ids: dict) -> None:
    mid, slots = _planned_match(client)
    name, pid = _outfielder(slots)
    resp = client.post(f"/api/matches/{mid}/withdraw-player", json={"player_id": pid, "preview": True})
    assert resp.status_code == 200
    data = resp.json()
    assert data["preview"] is True
    assert data["changes"]
    _check_minimal(_lineups(slots), _lineups(data["slots"]), data["changes"], name)
    # Nothing saved: the stored plan still has the player.
    stored = client.get(f"/api/matches/{mid}").json()["slots"]
    assert _lineups(stored) == _lineups(slots)


def test_withdraw_keeps_tinkering(client: TestClient, ids: dict) -> None:
    mid, slots = _planned_match(client)
    name, pid = _outfielder(slots)
    # Tinker a slot the player is NOT in: swap two outfielders' positions.
    k = next(i for i, s in enumerate(slots)
             if name not in {p["name"] for p in s["lineup"].values()})
    (pa, a), (pb, b) = [(p, v) for p, v in slots[k]["lineup"].items() if p != "GK"][:2]
    tinkered = client.post(f"/api/matches/{mid}/adjust", json={
        "edits": {str(k): {pa: b["id"], pb: a["id"]}},
        "locked_slots": [s["slot_index"] for s in slots],
    }).json()["slots"]

    data = client.post(f"/api/matches/{mid}/withdraw-player", json={"player_id": pid}).json()
    _check_minimal(_lineups(tinkered), _lineups(data["slots"]), data["changes"], name)
    if not any(c["slot_index"] == k for c in data["changes"]):
        assert _lineups(data["slots"])[k] == _lineups(tinkered)[k]

    # Saved, and the player is out of the match (not on the bench either).
    stored = client.get(f"/api/matches/{mid}").json()["slots"]
    assert _lineups(stored) == _lineups(data["slots"])
    assert all(pid not in {p["id"] for p in s["bench"]} for s in stored)
    # A second withdrawal of the same player is refused.
    again = client.post(f"/api/matches/{mid}/withdraw-player", json={"player_id": pid})
    assert again.status_code == 400


def test_started_match_is_refused(client: TestClient, ids: dict) -> None:
    mid, slots = _planned_match(client)
    _, pid = _outfielder(slots)
    client.post(f"/api/matches/{mid}/start")
    resp = client.post(f"/api/matches/{mid}/withdraw-player", json={"player_id": pid})
    assert resp.status_code == 400


def test_tournament_match_parity(client: TestClient, ids: dict) -> None:
    tid = client.post("/api/tournaments/", json=TOURNAMENT_BASE).json()["id"]
    data = client.post(f"/api/tournaments/{tid}/matches", json={
        "opponent": "Lions", "stage": "group", "available_player_ids": list(ids.values()),
    }).json()
    mid, slots = data["match"]["id"], data["slots"]
    name, pid = _outfielder(slots)
    out = client.post(f"/api/matches/{mid}/withdraw-player", json={"player_id": pid})
    assert out.status_code == 200
    _check_minimal(_lineups(slots), _lineups(out.json()["slots"]), out.json()["changes"], name)


# ── Add back ──────────────────────────────────────────────────────────────────

def test_add_back_after_withdrawal(client: TestClient, ids: dict) -> None:
    mid, slots = _planned_match(client)
    name, pid = _outfielder(slots)
    client.post(f"/api/matches/{mid}/withdraw-player", json={"player_id": pid})
    addable = client.get(f"/api/matches/{mid}/addable-players").json()
    assert [p["id"] for p in addable] == [pid]
    before = client.get(f"/api/matches/{mid}").json()["slots"]

    preview = client.post(
        f"/api/matches/{mid}/add-back-player", json={"player_id": pid, "preview": True},
    ).json()
    assert preview["changes"]
    assert _lineups(client.get(f"/api/matches/{mid}").json()["slots"]) == _lineups(before)

    data = client.post(f"/api/matches/{mid}/add-back-player", json={"player_id": pid}).json()
    touched = {(c["slot_index"], c["position"]) for c in data["changes"]}
    for i, (b, a) in enumerate(zip(_lineups(before), _lineups(data["slots"]))):
        for pos, n in b.items():
            if (i, pos) not in touched:
                assert a[pos] == n
    assert any(name in s.values() for s in _lineups(data["slots"]))
    assert client.get(f"/api/matches/{mid}/addable-players").json() == []
    # Already in → refused.
    again = client.post(f"/api/matches/{mid}/add-back-player", json={"player_id": pid})
    assert again.status_code == 400


# ── Tournament: out (or back) for the rest of the day ─────────────────────────

def _tournament(client: TestClient, ids: dict, n: int = 3) -> tuple[int, list[int]]:
    tid = client.post("/api/tournaments/", json=TOURNAMENT_BASE).json()["id"]
    mids = [
        client.post(f"/api/tournaments/{tid}/matches", json={
            "opponent": f"Opp{k}", "stage": "group", "available_player_ids": list(ids.values()),
        }).json()["match"]["id"]
        for k in range(n)
    ]
    return tid, mids


def test_tournament_withdraw_covers_matches_still_to_play(client: TestClient, ids: dict) -> None:
    tid, mids = _tournament(client, ids)
    client.post(f"/api/matches/{mids[0]}/start")  # match 1 under way → left alone
    pid = ids["Jago"]

    preview = client.post(f"/api/tournaments/{tid}/withdraw-player",
                          json={"player_id": pid, "preview": True}).json()
    assert [m["match"]["id"] for m in preview["matches"]] == mids[1:]
    saved = client.post(f"/api/tournaments/{tid}/withdraw-player", json={"player_id": pid}).json()
    # The preview is exactly what got saved.
    assert [_lineups(m["slots"]) for m in saved["matches"]] == \
        [_lineups(m["slots"]) for m in preview["matches"]]
    for mid in mids[1:]:
        slots = client.get(f"/api/matches/{mid}").json()["slots"]
        assert all("Jago" not in s.values() for s in _lineups(slots))
    assert any("Jago" in s.values()
               for s in _lineups(client.get(f"/api/matches/{mids[0]}").json()["slots"]))

    back = client.post(f"/api/tournaments/{tid}/withdraw-player",
                       json={"player_id": pid, "add": True})
    assert back.status_code == 200
    # Back in every remaining match (on the pitch or the bench) and playing again
    # — matches here are only 2 slots, so fair time across the day can mean
    # sitting one of them out.
    played = 0
    for mid in mids[1:]:
        slots = client.get(f"/api/matches/{mid}").json()["slots"]
        assert any(pid in {p["id"] for p in [*s["lineup"].values(), *s["bench"]]} for s in slots)
        played += sum("Jago" in s.values() for s in _lineups(slots))
    assert played >= 1
    # Nothing left to change → 400.
    assert client.post(f"/api/tournaments/{tid}/withdraw-player",
                       json={"player_id": pid, "add": True}).status_code == 400
