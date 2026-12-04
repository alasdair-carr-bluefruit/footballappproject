"""Configurable slots per period (▶ item 11) through the API: season + tournament parity."""
import pytest
from fastapi.testclient import TestClient

from tests.integration.test_matches import SQUAD_10

pytestmark = pytest.mark.integration


@pytest.fixture()
def squad_ids(client: TestClient) -> list[int]:
    for p in SQUAD_10:
        client.post("/api/squad/players", json=p)
    return [p["id"] for p in client.get("/api/squad/players").json()]


def _keeper_per_period(slots: list, spp: int) -> None:
    for i in range(1, len(slots)):
        if i % spp:
            assert slots[i]["lineup"]["GK"]["name"] == slots[i - 1]["lineup"]["GK"]["name"]


def test_advanced_slots_toggle_round_trip(client: TestClient) -> None:
    assert client.get("/api/squad/info").json()["advanced_slots"] is False
    assert client.put("/api/squad/info", json={"advanced_slots": True}).json()["advanced_slots"]
    # Leaving it out of an update leaves it alone (older clients).
    client.put("/api/squad/info", json={"team_name": "Reds"})
    assert client.get("/api/squad/info").json()["advanced_slots"] is True


def test_season_match_defaults_to_two_slots(client: TestClient, squad_ids: list[int]) -> None:
    m = client.post("/api/matches/", json={"date": "2026-12-05"}).json()
    assert m["slots_per_period"] == 2 and m["max_subs"] is None
    r = client.post(f"/api/matches/{m['id']}/rotation").json()
    assert len(r["slots"]) == 8
    assert r["match"]["slots_per_period"] == 2
    assert r["match"]["mid_period_subs"] == 2  # 5v5 preset


@pytest.mark.parametrize("spp", [1, 3, 4])
def test_season_match_with_custom_slots(client: TestClient, squad_ids: list[int], spp: int) -> None:
    m = client.post("/api/matches/", json={
        "date": "2026-12-05", "slots_per_period": spp, "max_subs": 1,
    }).json()
    r = client.post(f"/api/matches/{m['id']}/rotation")
    assert r.status_code == 200, r.text
    data = r.json()
    assert len(data["slots"]) == 4 * spp
    assert data["match"]["slots_per_period"] == spp
    assert data["match"]["mid_period_subs"] == 1
    _keeper_per_period(data["slots"], spp)
    # GET returns the same structure
    again = client.get(f"/api/matches/{m['id']}").json()
    assert len(again["slots"]) == 4 * spp and again["match"]["slots_per_period"] == spp


@pytest.mark.parametrize("body", [
    {"slots_per_period": 0}, {"slots_per_period": 5}, {"max_subs": 0},
])
def test_out_of_range_rejected(client: TestClient, body: dict) -> None:
    r = client.post("/api/matches/", json={"date": "2026-12-05", **body})
    assert r.status_code == 422


def test_edit_slots_then_regenerate(client: TestClient, squad_ids: list[int]) -> None:
    m = client.post("/api/matches/", json={"date": "2026-12-05"}).json()
    client.post(f"/api/matches/{m['id']}/rotation")
    u = client.put(f"/api/matches/{m['id']}", json={"slots_per_period": 3})
    assert u.status_code == 200 and u.json()["slots_per_period"] == 3
    r = client.post(f"/api/matches/{m['id']}/rotation").json()
    assert len(r["slots"]) == 12


def test_minutes_follow_slots_per_period(client: TestClient, squad_ids: list[int]) -> None:
    """30-min halves split into 3 → 10-minute slots (the real coach request)."""
    m = client.post("/api/matches/", json={
        "date": "2026-12-05", "team_size": 7, "formation": "2-3-1",
        "quarters": 2, "quarter_length_mins": 30, "slots_per_period": 3,
    }).json()
    client.post(f"/api/matches/{m['id']}/rotation")
    players = client.get(f"/api/matches/{m['id']}/stats").json()["players"]
    assert players
    for p in players:
        assert p["minutes"] == pytest.approx(p["slots_played"] * 10)
    assert sum(p["slots_played"] for p in players) == 6 * 7


def test_tournament_slots_per_period(client: TestClient, squad_ids: list[int]) -> None:
    t = client.post("/api/tournaments/", json={
        "name": "Cup", "date": "2026-12-06", "team_size": 5, "formation": "1-2-1",
        "match_duration_mins": 20, "has_halftime": True, "slots_per_period": 3,
    })
    assert t.status_code == 201, t.text
    t = t.json()
    assert t["slots_per_period"] == 3
    r = client.post(f"/api/tournaments/{t['id']}/matches", json={
        "opponent": "Lions", "stage": "group", "available_player_ids": squad_ids,
    })
    assert r.status_code == 200, r.text
    data = r.json()
    assert len(data["slots"]) == 6 and data["match"]["slots_per_period"] == 3
    _keeper_per_period(data["slots"], 3)

    # Changing it on the tournament regenerates the planned matches.
    u = client.put(f"/api/tournaments/{t['id']}", json={"slots_per_period": 1})
    assert u.status_code == 200 and u.json()["slots_per_period"] == 1
    match_id = data["match"]["id"]
    assert len(client.get(f"/api/matches/{match_id}").json()["slots"]) == 2
