"""Playwright e2e — Phase D "Review the plan" screen (season + tournament).

Generating a plan now lands on the dedicated #screen-review (a per-player
rotation grid + Tinker/Start/Back), rather than dropping straight onto the pitch.
Parity is exercised across both flows; the tournament also gets a combined
"Review all plans" page that stacks one grid per match.
"""

import re

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.e2e


def _season_generate(page: Page, base: str) -> None:
    page.goto(base + "/")
    page.click("#btn-season-mode")
    page.click("#btn-go-new-match")
    page.fill("#opponent-input", "Rovers")
    page.click("#btn-select-players")
    page.click("#btn-generate")


def _tournament_open_first(page: Page, base: str) -> None:
    page.goto(base + "/")
    page.click("#btn-tournament-mode")
    page.click("#btn-new-tournament")
    page.fill("#tournament-name-input", "Summer Cup")
    page.click("#btn-create-tournament")
    page.click("#btn-generate-all-matches")
    page.locator("#lobby-match-list .match-item-main").first.click()


_NAV = {"season": _season_generate, "tournament": _tournament_open_first}


@pytest.mark.parametrize("flow", ["season", "tournament"])
def test_generation_lands_on_review_with_grid(seeded_squad, page: Page, flow):
    """Both flows land on #screen-review showing the compact position grid
    (position rows), a per-player slots strip, and the single-match actions."""
    _NAV[flow](page, seeded_squad)

    expect(page.locator("#screen-review")).to_be_visible()
    expect(page.locator("#screen-pitch")).to_be_hidden()

    # Compact position grid: a GK row + outfield position rows. Grids are split
    # into stacked 4-column tables: an 8-slot season match (4 quarters) → two
    # tables (Q1a–Q2b / Q3a–Q4b); the 2-slot tournament default stays single.
    expected_grids = {"season": 2, "tournament": 1}[flow]
    expect(page.locator("#review-grid .plan-grid")).to_have_count(expected_grids)
    expect(page.locator("#review-grid .plan-rowlabel").first).to_have_text("GK")
    # Per-player slots strip preserves the fairness overview.
    expect(page.locator("#review-grid .plan-count-chip")).not_to_have_count(0)

    # Actions offered on a single-match review.
    expect(page.locator("#review-actions-single")).to_be_visible()
    expect(page.locator("#btn-review-start")).to_be_visible()
    expect(page.locator("#btn-review-view")).to_be_visible()


@pytest.mark.parametrize("flow", ["season", "tournament"])
def test_review_browse_tinker_and_start(seeded_squad, page: Page, flow):
    """'View on pitch' browses slots read-only (Prev/Next work); the pitch's
    Tinker toggles editing; '◀ Plan' returns; Start goes live."""
    _NAV[flow](page, seeded_squad)
    expect(page.locator("#screen-review")).to_be_visible()

    # View on pitch → browse mode (edit OFF), so slot nav works.
    page.click("#btn-review-view")
    expect(page.locator("#screen-pitch")).to_be_visible()
    expect(page.locator("#edit-mode-badge")).to_be_hidden()

    # Flick to the next slot — the counter advances (no sub interstitial in the way).
    expect(page.locator("#slot-counter")).to_contain_text("Slot 1 of")
    page.click("#btn-next")
    expect(page.locator("#slot-counter")).to_contain_text("Slot 2 of")

    # Tinker toggles the editor on/off on the pitch.
    page.click("#btn-adjust")
    expect(page.locator("#edit-mode-badge")).to_be_visible()
    page.click("#btn-adjust")
    expect(page.locator("#edit-mode-badge")).to_be_hidden()

    # "◀ Plan" pill returns to the review grid.
    page.click("#btn-review-plan")
    expect(page.locator("#screen-review")).to_be_visible()

    # Start from the review screen → live pitch.
    page.click("#btn-review-start")
    expect(page.locator("#screen-pitch")).to_be_visible()
    expect(page.locator("#slot-label .slot-live-badge")).to_be_visible()


@pytest.mark.parametrize("flow", ["season", "tournament"])
def test_tinker_edit_is_local_and_offers_following_recalc(seeded_squad, page: Page, flow):
    """A tinker edit applies locally (bench player lands on the pitch) and the
    explicit 'Recalculate rest of match' button appears while tinkering — hidden
    on the final slot, where nothing follows. Parity across both flows."""
    _NAV[flow](page, seeded_squad)
    expect(page.locator("#screen-review")).to_be_visible()

    page.click("#btn-review-view")
    expect(page.locator("#screen-pitch")).to_be_visible()

    # Not tinkering yet → recalc button hidden.
    expect(page.locator("#btn-recalc-following")).to_be_hidden()

    # Enter tinker on slot 1 (not the last) → recalc button offered.
    expect(page.locator("#slot-counter")).to_contain_text("Slot 1 of")
    page.click("#btn-adjust")
    expect(page.locator("#edit-mode-badge")).to_be_visible()
    expect(page.locator("#btn-recalc-following")).to_be_visible()

    # A bench swap applies locally: pick the first bench player and slot them in.
    bench_name = page.locator("#bench-list .bench-player .bench-name").first.inner_text().strip()
    # Open the swap picker on an outfield player (last circle avoids the GK row),
    # then choose the bench player.
    page.locator("#pitch .player-circle").last.click()
    expect(page.locator("#swap-overlay")).to_be_visible()
    page.locator("#swap-list .swap-item", has_text=bench_name).first.click()
    expect(page.locator("#swap-overlay")).to_be_hidden()
    # The edit persisted — the swapped-in player is now on the pitch.
    expect(page.locator("#pitch .player-circle .circle-name", has_text=bench_name)).not_to_have_count(0)

    # The edit is LOCAL: only the edited slot (slot 1) carries the LOCKED badge.
    expect(page.locator("#slot-label .slot-locked-badge")).to_have_count(1)
    page.click("#btn-adjust")  # leave edit mode so Next is enabled
    page.click("#btn-next")
    expect(page.locator("#slot-counter")).to_contain_text("Slot 2 of")
    expect(page.locator("#slot-label .slot-locked-badge")).to_have_count(0)

    # On the final slot, recalc is hidden (no following slots to regenerate).
    last = int(page.locator("#slot-counter").inner_text().split("of")[-1])
    for _ in range(last - 2):
        page.click("#btn-next")
    expect(page.locator("#slot-counter")).to_contain_text(f"Slot {last} of")
    page.click("#btn-adjust")
    expect(page.locator("#edit-mode-badge")).to_be_visible()
    expect(page.locator("#btn-recalc-following")).to_be_hidden()


@pytest.mark.parametrize("flow,col_a,col_b", [("season", 0, 2), ("tournament", 0, 1)])
def test_review_whole_quarter_swap(seeded_squad, page: Page, flow, col_a, col_b):
    """Tapping two quarter column-headers on the review screen swaps their whole
    line-ups and leaves every other column untouched. Parity across both flows."""
    _NAV[flow](page, seeded_squad)
    expect(page.locator("#screen-review")).to_be_visible()

    # Swapping now lives behind the Tinker toggle — the grid opens read-only.
    expect(page.locator("#review-swap-hint")).to_be_hidden()
    page.click("#btn-review-tinker")
    expect(page.locator("#review-tinker-badge")).to_be_visible()
    expect(page.locator("#review-swap-hint")).to_be_visible()

    grid = page.locator("#review-grid .plan-grid").first

    def gk_tokens():
        return [c.inner_text().strip() for c in grid.locator(".plan-cell.pos-gk").all()]

    before = gk_tokens()
    heads = grid.locator(".plan-head")

    # First tap arms the swap: that header highlights and the hint goes active.
    heads.nth(col_a).click()
    expect(grid.locator(".plan-head-selected")).to_have_count(1)
    expect(page.locator("#review-swap-hint.review-swap-hint-active")).to_be_visible()

    # Second tap swaps the two whole columns and clears the selection.
    heads.nth(col_b).click()
    expect(grid.locator(".plan-head-selected")).to_have_count(0)

    after = gk_tokens()
    expected = before.copy()
    expected[col_a], expected[col_b] = expected[col_b], expected[col_a]
    assert after == expected, f"{flow}: expected {expected}, got {after}"


@pytest.mark.parametrize("flow", ["season", "tournament"])
def test_review_cell_tinker_swaps_a_player(seeded_squad, page: Page, flow):
    """On the single-match review, the grid is read-only until Tinker is on; then
    tapping a player cell opens the swap picker and the pick lands in that cell.
    Parity across both flows."""
    _NAV[flow](page, seeded_squad)
    expect(page.locator("#screen-review")).to_be_visible()

    # Read-only until Tinker: no editable cells.
    expect(page.locator("#review-grid .plan-cell-editable")).to_have_count(0)
    page.click("#btn-review-tinker")
    expect(page.locator("#review-tinker-badge")).to_be_visible()
    expect(page.locator("#review-grid .plan-cell-editable")).not_to_have_count(0)

    grid = page.locator("#review-grid .plan-grid").first
    # Tap an outfield cell (last editable cell avoids the GK row) → swap picker.
    cell = grid.locator(".plan-cell-editable").last
    before = cell.inner_text().strip()
    cell.click()
    expect(page.locator("#swap-overlay")).to_be_visible()
    # The picker names who/where is being replaced, and lists this slot's bench
    # subs first (flagged with the bench accent) before on-pitch rearrange options.
    expect(page.locator("#swap-subtitle")).not_to_have_text("")
    expect(page.locator("#swap-list .swap-item").first).to_have_class(
        re.compile(r"swap-item-bench"))
    page.locator("#swap-list .swap-item").first.click()
    expect(page.locator("#swap-overlay")).to_be_hidden()

    # The swap landed: that grid cell now shows a different player, and the grid
    # is still editable (Tinker stays on across the re-render).
    expect(grid.locator(".plan-cell-editable").last).not_to_have_text(before)
    expect(page.locator("#review-tinker-badge")).to_be_visible()


def test_tournament_all_plans_card_tinker_swaps_in_place(seeded_squad, page: Page):
    """Each card on the 'Review all plans' page tinkers its own plan: its own
    Tinker toggle, a per-card slots-per-player strip, and a cell swap that lands
    in that card without touching the others."""
    page.goto(seeded_squad + "/")
    page.click("#btn-tournament-mode")
    page.click("#btn-new-tournament")
    page.fill("#tournament-name-input", "Cup Tinker")
    page.click("#btn-create-tournament")
    page.click("#btn-generate-all-matches")
    page.click("#btn-tournament-review")
    expect(page.locator("#screen-review")).to_be_visible()

    card = page.locator("#review-grid .review-card").first
    # Per-card totals are shown (the fairness overview, in both flows now).
    expect(card.locator(".plan-count-chip")).not_to_have_count(0)
    # Read-only until this card's Tinker is pressed.
    expect(card.locator(".plan-cell-editable")).to_have_count(0)
    card.locator(".review-tinker-btn").click()
    expect(card.locator(".plan-cell-editable")).not_to_have_count(0)

    cell = card.locator(".plan-cell-editable").last
    before = cell.inner_text().strip()
    cell.click()
    expect(page.locator("#swap-overlay")).to_be_visible()
    page.locator("#swap-list .swap-item").first.click()
    expect(page.locator("#swap-overlay")).to_be_hidden()
    expect(card.locator(".plan-cell-editable").last).not_to_have_text(before)


def test_tournament_review_all_plans_stacks_a_grid_per_match(seeded_squad, page: Page):
    """The lobby's 'Review all plans' generates any missing rotations and shows
    one read-only card (with its own grid) per match; 'Open ▶' drops into that
    match's own review where Start lives."""
    page.goto(seeded_squad + "/")
    page.click("#btn-tournament-mode")
    page.click("#btn-new-tournament")
    page.fill("#tournament-name-input", "Cup Review")
    page.click("#btn-create-tournament")
    page.click("#btn-generate-all-matches")
    expect(page.locator("#screen-tournament-lobby")).to_be_visible()

    page.click("#btn-tournament-review")
    expect(page.locator("#screen-review")).to_be_visible()

    # Combined page: at least one match card, each with a position grid;
    # single-match actions hidden (you start matches individually from their own review).
    cards = page.locator("#review-grid .review-card")
    expect(cards).not_to_have_count(0)
    # The tournament default is a single 2-slot period → one table per card.
    expect(cards.first.locator(".plan-grid")).to_have_count(1)
    expect(page.locator("#review-actions-single")).to_be_hidden()

    # Open ▶ → that match's single review, where Start Match is offered.
    cards.first.locator(".review-open-btn").click()
    expect(page.locator("#screen-review")).to_be_visible()
    expect(page.locator("#review-actions-single")).to_be_visible()
    expect(page.locator("#btn-review-start")).to_be_visible()


@pytest.mark.parametrize("flow", ["season", "tournament"])
def test_review_player_unavailable_withdraws_with_preview(seeded_squad, page: Page, flow):
    """Late withdrawal: while tinkering, "Player unavailable" → pick a player →
    a preview of the few changes → confirm. The player is gone from the plan and
    the overlay closes. Parity across both flows."""
    _NAV[flow](page, seeded_squad)
    expect(page.locator("#screen-review")).to_be_visible()
    expect(page.locator("#btn-review-withdraw")).to_be_hidden()
    page.click("#btn-review-tinker")
    page.click("#btn-review-withdraw")

    overlay = page.locator("#withdraw-overlay")
    expect(overlay).to_be_visible()
    first = overlay.locator(".swap-item .swap-name").first
    name = first.inner_text().strip()
    first.click()
    expect(page.locator("#withdraw-title")).to_contain_text(f"{name} can't make it")
    expect(overlay.locator(".withdraw-change")).not_to_have_count(0)
    page.click("#btn-withdraw-confirm")
    expect(overlay).to_be_hidden()
    expect(page.locator("#toast, .toast").first).to_contain_text(f"{name} taken out")

    # Gone from the per-player counts strip (one chip per player in the plan).
    chips = page.locator("#review-grid .plan-count-chip")
    expect(chips.first).to_be_visible()
    chip_names = [c.inner_text().rsplit(" ", 1)[0].strip() for c in chips.all()]
    assert name not in chip_names, chip_names


@pytest.mark.parametrize("flow", ["season", "tournament"])
def test_review_add_back_after_withdrawal(seeded_squad, page: Page, flow):
    """"Add a player" offers whoever isn't in the match; picking the child just
    taken out previews their way back in and puts them back in the plan."""
    _NAV[flow](page, seeded_squad)
    page.click("#btn-review-tinker")
    page.click("#btn-review-withdraw")
    overlay = page.locator("#withdraw-overlay")
    first = overlay.locator(".swap-item .swap-name").first
    name = first.inner_text().strip()
    first.click()
    if flow == "tournament":
        # Defaults to the rest of the tournament; the coach can narrow it.
        expect(page.locator("#withdraw-scope")).to_be_visible()
        expect(page.locator('#withdraw-scope [data-scope="tournament"].active')).to_be_visible()
        expect(overlay.locator(".withdraw-match-head")).not_to_have_count(0)
        page.click('#withdraw-scope [data-scope="match"]')
        expect(overlay.locator(".withdraw-match-head")).to_have_count(0)
    else:
        expect(page.locator("#withdraw-scope")).to_be_hidden()
    expect(overlay.locator(".withdraw-change")).not_to_have_count(0)
    page.click("#btn-withdraw-confirm")
    expect(overlay).to_be_hidden()

    page.click("#btn-review-addback")
    expect(overlay).to_be_visible()
    expect(page.locator("#withdraw-title")).to_contain_text("playing after all")
    overlay.locator(".swap-item .swap-name", has_text=name).click()
    expect(page.locator("#withdraw-title")).to_contain_text(f"{name} is playing")
    page.click("#btn-withdraw-confirm")
    expect(overlay).to_be_hidden()
    chips = page.locator("#review-grid .plan-count-chip")
    chip_names = [c.inner_text().rsplit(" ", 1)[0].strip() for c in chips.all()]
    assert name in chip_names, chip_names


def test_tournament_all_plans_card_withdraw_for_rest_of_day(seeded_squad, page: Page):
    """From a card on 'Review all plans', "Player unavailable" for the rest of the
    tournament takes the child out of every card's plan."""
    page.goto(seeded_squad + "/")
    page.click("#btn-tournament-mode")
    page.click("#btn-new-tournament")
    page.fill("#tournament-name-input", "Cup Withdraw")
    page.click("#btn-create-tournament")
    page.click("#btn-generate-all-matches")
    page.click("#btn-tournament-review")
    cards = page.locator("#review-grid .review-card")
    expect(cards.first).to_be_visible()
    card = cards.first
    expect(card.locator(".review-withdraw-btn")).to_be_hidden()
    card.locator(".review-tinker-btn").click()
    card.locator(".review-withdraw-btn").click()

    overlay = page.locator("#withdraw-overlay")
    first = overlay.locator(".swap-item .swap-name").first
    name = first.inner_text().strip()
    first.click()
    expect(page.locator('#withdraw-scope [data-scope="tournament"].active')).to_be_visible()
    expect(overlay.locator(".withdraw-match-head")).not_to_have_count(0)
    page.click("#btn-withdraw-confirm")
    expect(overlay).to_be_hidden()

    expect(cards.first.locator(".plan-count-chip").first).to_be_visible()
    for i in range(cards.count()):
        chips = cards.nth(i).locator(".plan-count-chip")
        names = [c.inner_text().rsplit(" ", 1)[0].strip() for c in chips.all()]
        assert name not in names, (i, names)
