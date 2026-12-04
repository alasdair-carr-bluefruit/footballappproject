"""Playwright e2e — "Advanced slot management" (configurable slots per period).

Off (the default) the setup forms look exactly as before. On (team switch) the
coach picks rotations per quarter/half, sees a live "N slots total · M min each"
readout, and the plan + live match follow that structure. Season ⇄ tournament
parity.
"""

import httpx
import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.e2e


@pytest.fixture()
def advanced_slots(seeded_squad):
    httpx.put(seeded_squad + "/api/squad/info", json={"advanced_slots": True},
              timeout=10).raise_for_status()
    yield seeded_squad
    httpx.put(seeded_squad + "/api/squad/info", json={"advanced_slots": False},
              timeout=10).raise_for_status()


def _open_setup(page: Page, base: str, flow: str) -> None:
    page.goto(base + "/")
    if flow == "season":
        page.click("#btn-season-mode")
        page.click("#btn-go-new-match")
        expect(page.locator("#screen-new-match")).to_be_visible()
    else:
        page.click("#btn-tournament-mode")
        page.click("#btn-new-tournament")
        expect(page.locator("#screen-new-tournament")).to_be_visible()


@pytest.mark.parametrize("flow", ["season", "tournament"])
def test_controls_hidden_by_default(seeded_squad, page: Page, flow):
    _open_setup(page, seeded_squad, flow)
    wrap = "#match-advanced-slots" if flow == "season" else "#tournament-advanced-slots"
    expect(page.locator(wrap)).to_be_hidden()


@pytest.mark.parametrize("flow", ["season", "tournament"])
def test_three_rotations_per_period_end_to_end(advanced_slots, page: Page, flow):
    _open_setup(page, advanced_slots, flow)
    if flow == "season":
        expect(page.locator("#match-advanced-slots")).to_be_visible()
        # 5v5 default: 4 quarters × 10 min. Live readout as the coach picks.
        expect(page.locator("#slots-readout")).to_have_text("8 slots total · 5 min each")
        page.click("#slots-picker [data-spp='3']")
        expect(page.locator("#slots-readout")).to_have_text("12 slots total · 3.3 min each")
        page.fill("#match-length", "12")
        expect(page.locator("#slots-readout")).to_have_text("12 slots total · 4 min each")
        page.click("#slots-picker [data-spp='1']")
        expect(page.locator("#match-max-subs-row")).to_be_hidden()  # no mid-quarter subs
        page.click("#slots-picker [data-spp='3']")
        expect(page.locator("#match-max-subs-row")).to_be_visible()
        page.fill("#opponent-input", "Slots FC")
        page.click("#btn-select-players")
        page.click("#btn-generate")
        total, readout = 12, "12 slots total · 4 min each"
    else:
        page.fill("#tournament-name-input", "Slots Cup")
        page.fill("#tournament-duration", "30")
        page.check("#tournament-halftime")
        expect(page.locator("#tournament-advanced-slots")).to_be_visible()
        page.click("#tournament-slots-picker [data-spp='3']")
        expect(page.locator("#tournament-slots-readout")).to_have_text(
            "6 slots total · 5 min each")
        page.click("#btn-create-tournament")
        page.click("#btn-generate-all-matches")
        page.locator("#lobby-match-list .match-item-main").first.click()
        total, readout = 6, "6 slots total · 5 min each"

    expect(page.locator("#screen-review")).to_be_visible()
    expect(page.locator("#screen-review .plan-slots-readout").first).to_have_text(f"{readout} Beta")
    # Headers group whole periods: first period is start, then minute marks.
    heads = page.locator("#screen-review .plan-grid .plan-head")
    expect(heads.nth(0)).to_contain_text("start")
    expect(heads.nth(1)).to_contain_text("+")

    page.click("#btn-review-start")
    expect(page.locator("#slot-counter")).to_have_text(f"Slot 1 of {total}")
    expect(page.locator("#slot-label")).to_contain_text("1a")


def test_editing_keeps_slots_even_with_switch_off(seeded_squad, page: Page):
    """A match already using 3 rotations keeps them when edited after the team
    switch is turned off — the controls show for that match, set to 3."""
    with httpx.Client(base_url=seeded_squad, timeout=10) as api:
        m = api.post("/api/matches/", json={"date": "2026-12-05", "opponent": "Keepers",
                                            "slots_per_period": 3}).json()
        assert m["slots_per_period"] == 3
    page.goto(seeded_squad + "/")
    page.click("#btn-season-mode")
    page.locator("#match-list .match-item", has_text="Keepers").first.locator(
        ".match-edit").click()
    expect(page.locator("#match-advanced-slots")).to_be_visible()
    expect(page.locator("#slots-picker [data-spp='3']")).to_have_class("size-btn active")
