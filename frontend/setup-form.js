import { state, isAdvancedSlots, slotsReadout } from "./state.js";

// ── Fairness slider + rotation radios (shared by season new-match screen and
// tournament new/edit screen — NOT the pitch renderer, see pitch.js for the
// DEF_KEYS-family formation-layout helpers, which are a different concern) ──

// Light-hearted warnings for the competitive end of the slider — a fresh one
// each time the coach slides into the zone (think Ted Lasso, not Roy Kent)
const COMPETITIVE_QUIPS = [
  "Careful, Sir Alex! It's grassroots, not a cup final.",
  "Even Klopp rotates his squad! Give the bench a run.",
  "Parking the bus? Make sure everyone gets on it first.",
  "Save the tactical masterclass; let's ensure everyone gets a game.",
  "Great team, but remember: no Ballon d'Ors at this level.",
  "Three points are nice, but so is equal playing time.",
  "Steady on, Pep — this isn't the Champions League.",
  "Think more Ted Lasso, less Roy Kent.",
  "Relax — the scouts aren't watching. Everyone gets a run-out.",
  "The real trophy is the post-match snack bag.",
];

function pickCompetitiveQuip() {
  let i;
  do {
    i = Math.floor(Math.random() * COMPETITIVE_QUIPS.length);
  } while (i === state.lastQuipIndex);
  state.lastQuipIndex = i;
  return COMPETITIVE_QUIPS[i];
}

// The serious caution ships as the element's own text (season + tournament have
// one; the knockout slider deliberately doesn't — being competitive for a final
// is the whole point of that control). Cache it the first time, because the
// render below replaces the element's contents and would otherwise lose it.
function cautionFor(warn) {
  if (warn.dataset.caution === undefined) warn.dataset.caution = warn.textContent.trim();
  return warn.dataset.caution;
}

function updateFairnessLabel(value, elId = "fairness-value", warnId = "fairness-warning") {
  const el = document.getElementById(elId);
  const warn = document.getElementById(warnId);
  const v = parseInt(value);
  if (v <= 15) el.textContent = "Equal play — everyone gets the same time";
  else if (v <= 40) el.textContent = "Mostly fair — slight edge for stronger players";
  else if (v <= 60) el.textContent = "Balanced — skill matters but everyone plays";
  else if (v <= 85) el.textContent = "Competitive — best players get more time";
  else el.textContent = "Win mode — strongest lineup prioritised";
  if (warn) {
    const show = v > 60;
    // Render the caution AND a quip, not one instead of the other. The quip used
    // to overwrite the caution's text, so a coach sliding into the competitive
    // zone only ever saw the joke and never the actual warning. Fresh quip each
    // time the zone is entered; the caution is constant.
    if (show && warn.hidden) {
      const caution = cautionFor(warn);
      warn.innerHTML =
        (caution ? `<span class="fairness-warning-caution">${caution}</span>` : "") +
        `<span class="fairness-warning-quip">${pickCompetitiveQuip()}</span>`;
    }
    warn.hidden = !show;
  }
}

document.getElementById("fairness-slider").addEventListener("input", e => {
  updateFairnessLabel(e.target.value);
});

function getRotationValue(formPrefix = "") {
  const name = formPrefix ? `${formPrefix}-rotation` : "rotation";
  const checked = document.querySelector(`input[name="${name}"]:checked`);
  return checked ? parseInt(checked.value) : 50;
}

// ── Team size & formation pickers (season + tournament) ─────────────────────
// Season and tournament run structurally identical size/formation pickers over
// different DOM ids and different state slots; these two helpers parametrise the
// shared body so the flows differ only in what they pass in.

// Highlight the active size button within a given picker container.
function highlightActiveSize(pickerId, size) {
  document.querySelectorAll(`${pickerId} .size-btn`).forEach(btn => {
    btn.classList.toggle("active", parseInt(btn.dataset.size) === size);
  });
}

// Populate a formation <select> from the cached game-config for `size`, falling
// back to a hard-coded default per size when configs haven't loaded yet.
function buildFormationOptions(selectId, size) {
  const select = document.getElementById(selectId);
  select.innerHTML = "";
  if (state.gameConfigs && state.gameConfigs[String(size)]) {
    const cfg = state.gameConfigs[String(size)];
    cfg.formations.forEach(f => {
      const opt = document.createElement("option");
      opt.value = f.notation;
      opt.textContent = f.notation;
      if (f.notation === cfg.default_formation) opt.selected = true;
      select.appendChild(opt);
    });
  } else {
    const defaults = { 5: "1-2-1", 6: "1-3-1", 7: "2-3-1", 9: "3-3-2", 11: "4-4-2" };
    const opt = document.createElement("option");
    opt.value = defaults[size] || "1-2-1";
    opt.textContent = opt.value;
    select.appendChild(opt);
  }
}

// Default minutes per period by team size (editable on the form).
// 5v5/6v6 = 10-min quarters, 7v7 = 12.5-min quarters, 9v9 = 30-min halves.
const PERIOD_MINUTES = { 5: 10, 6: 10, 7: 12.5, 9: 30 };

// Label + max reflect the period type: quarters cap at 22.5 min, halves at 45.
function updateLengthConstraints() {
  const halves = state.selectedPeriods === 2;
  const label = document.getElementById("match-length-label");
  if (label) label.textContent = halves ? "Minutes per half" : "Minutes per quarter";
  const input = document.getElementById("match-length");
  if (input) input.max = halves ? "45" : "22.5";
  renderSeasonSlots();
}

// ── Slots per period ("Advanced slot management") — season + tournament ──
// How many slots each quarter/half splits into. Worded as "how often do you sub?";
// the live readout ("12 slots total · 10 min each") makes a mis-set match obvious.
const SLOT_HINTS = {
  1: w => `Subs only at the ${w} break`,
  2: w => `Start of the ${w} + one sub half-way through`,
  3: w => `Start of the ${w} + two subs during it`,
  4: w => `Start of the ${w} + three subs during it`,
};

function renderSlotsControl({ pickerId, hintId, readoutId, wrapId, spp, periods, periodMins, word }) {
  document.querySelectorAll(`#${pickerId} .size-btn`).forEach(btn => {
    btn.classList.toggle("active", parseInt(btn.dataset.spp) === spp);
  });
  document.querySelectorAll(`#${wrapId} .slots-period-word`).forEach(el => { el.textContent = word; });
  document.getElementById(hintId).textContent = SLOT_HINTS[spp](word);
  document.getElementById(readoutId).textContent =
    periodMins > 0 ? slotsReadout(periods, periodMins, spp) : "";
}

// Show the controls when the team has the switch on, or the match being edited
// already uses non-default values (so they're never silently reset).
function showAdvancedSlots(wrapId, force = false) {
  document.getElementById(wrapId).hidden = !(isAdvancedSlots() || force);
}

function renderSeasonSlots() {
  if (!document.getElementById("slots-picker")) return;
  const spp = state.selectedSpp || 2;
  const halves = state.selectedPeriods === 2;
  renderSlotsControl({
    pickerId: "slots-picker", hintId: "slots-hint", readoutId: "slots-readout",
    wrapId: "match-advanced-slots", spp,
    periods: state.selectedPeriods || 4,
    periodMins: parseFloat(document.getElementById("match-length").value) || 0,
    word: halves ? "half" : "quarter",
  });
  // No mid-period sub points with one slot per period → no sub limit to set.
  document.getElementById("match-max-subs-row").hidden = spp === 1;
}

function selectSlots(spp) {
  state.selectedSpp = spp;
  renderSeasonSlots();
}

function renderTournamentSlots() {
  const halftime = document.getElementById("tournament-halftime").checked;
  const periods = halftime ? 2 : 1;
  const duration = parseFloat(document.getElementById("tournament-duration").value) || 0;
  renderSlotsControl({
    pickerId: "tournament-slots-picker", hintId: "tournament-slots-hint",
    readoutId: "tournament-slots-readout", wrapId: "tournament-advanced-slots",
    spp: state.tournamentSelectedSpp || 2, periods,
    periodMins: duration / periods, word: halftime ? "half" : "match",
  });
}

function tournamentSelectSlots(spp) {
  state.tournamentSelectedSpp = spp;
  renderTournamentSlots();
}

// The season sub limit to send: null = the size's preset (so a preset change
// follows), and always null with one slot per period (no mid-period subs).
function seasonMaxSubs() {
  const select = document.getElementById("match-max-subs");
  if (state.selectedSpp === 1 || !select || !select.value) return null;
  return select.selectedOptions[0]?.dataset.preset === "1" ? null : parseInt(select.value);
}

document.getElementById("slots-picker").addEventListener("click", e => {
  const btn = e.target.closest(".size-btn");
  if (btn) selectSlots(parseInt(btn.dataset.spp));
});
document.getElementById("tournament-slots-picker").addEventListener("click", e => {
  const btn = e.target.closest(".size-btn");
  if (btn) tournamentSelectSlots(parseInt(btn.dataset.spp));
});
document.getElementById("match-length").addEventListener("input", renderSeasonSlots);
document.getElementById("tournament-duration").addEventListener("input", renderTournamentSlots);
document.getElementById("tournament-halftime").addEventListener("change", renderTournamentSlots);

// ── Season: size drives formation options + period count ──
function selectSize(size) {
  state.selectedSize = size;
  highlightActiveSize("#size-picker", size);
  selectPeriods(size >= 9 ? 2 : 4);
  buildFormationOptions("formation-select", size);
  buildMaxSubsOptions(size, null, "match-max-subs");
  const lengthInput = document.getElementById("match-length");
  if (lengthInput) lengthInput.value = String(PERIOD_MINUTES[size] ?? 10);
  updateLengthConstraints();
}

function selectPeriods(periods) {
  state.selectedPeriods = periods;
  document.querySelectorAll("#period-picker .size-btn").forEach(btn => {
    btn.classList.toggle("active", parseInt(btn.dataset.periods) === periods);
  });
  updateLengthConstraints();
}

document.getElementById("period-picker").addEventListener("click", e => {
  const btn = e.target.closest(".size-btn");
  if (btn) selectPeriods(parseInt(btn.dataset.periods));
});

document.getElementById("size-picker").addEventListener("click", e => {
  const btn = e.target.closest(".size-btn");
  if (btn) selectSize(parseInt(btn.dataset.size));
});

// Per-size preset mid-period sub cap (fallback if game-configs aren't cached yet).
const PRESET_MAX_SUBS = { 5: 2, 6: 2, 7: 3, 9: 4 };

// Populate the tournament max-subs picker. Bounds scale with team size (1 up to
// the outfield count = size − 1); the default is the size's preset mid_period_subs.
// A caller-supplied `selected` (or the current value, on a size change) is kept if
// it still fits the new size's range.
function buildMaxSubsOptions(size, selected, selectId = "tournament-max-subs") {
  const select = document.getElementById(selectId);
  if (!select) return;
  const outfieldMax = Math.max(1, size - 1);
  const cfg = state.gameConfigs && state.gameConfigs[String(size)];
  const preset = cfg?.mid_period_subs ?? PRESET_MAX_SUBS[size] ?? Math.min(2, outfieldMax);
  const prev = selected != null ? Number(selected) : Number(select.value);
  const keep = Number.isFinite(prev) && prev >= 1 && prev <= outfieldMax ? prev : null;
  const chosen = keep ?? Math.min(preset, outfieldMax);
  select.innerHTML = "";
  for (let n = 1; n <= outfieldMax; n++) {
    const opt = document.createElement("option");
    opt.value = String(n);
    opt.textContent = n === preset ? `${n} (default)` : String(n);
    if (n === preset) opt.dataset.preset = "1";
    if (n === chosen) opt.selected = true;
    select.appendChild(opt);
  }
}

// ── Tournament: size drives formation + max-subs options (no period picker) ──
function tournamentSelectSize(size, maxSubs) {
  state.tournamentSelectedSize = size;
  highlightActiveSize("#tournament-size-picker", size);
  buildFormationOptions("tournament-formation-select", size);
  buildMaxSubsOptions(size, maxSubs);
  renderTournamentSlots();
}

document.getElementById("tournament-size-picker").addEventListener("click", e => {
  const btn = e.target.closest(".size-btn");
  if (btn) tournamentSelectSize(parseInt(btn.dataset.size));
});

document.getElementById("tournament-fairness-slider").addEventListener("input", e => {
  updateFairnessLabel(e.target.value, "tournament-fairness-value", "tournament-fairness-warning");
});

// Click-to-reveal field explanations: an (?) info button toggles its .field-info
// panel (id in data-info) instead of showing the help text permanently. Delegated
// so it covers every .info-btn (season + tournament share-gk, and any future ones).
document.addEventListener("click", e => {
  const btn = e.target.closest(".info-btn[data-info]");
  if (!btn) return;
  const panel = document.getElementById(btn.dataset.info);
  if (!panel) return;
  const show = panel.hidden;
  panel.hidden = !show;
  btn.setAttribute("aria-expanded", String(show));
});

// ── "8 of 9 coming" availability count (season + tournament player pickers) ──
// Every row starts ticked, so without a count it's easy to plan in a child who
// isn't there. A MutationObserver keeps it right through re-renders and guest
// rows being added/removed; a delegated change listener covers the ticks.
function bindAvailCount(listId, countId) {
  const list = document.getElementById(listId);
  const out = document.getElementById(countId);
  if (!list || !out) return;
  const update = () => {
    const boxes = list.querySelectorAll('input[type="checkbox"]');
    const ticked = list.querySelectorAll('input[type="checkbox"]:checked').length;
    const rested = [...list.querySelectorAll('.reason-chip.active[data-reason="rested"]')]
      .filter(c => !c.closest(".avail-item")?.querySelector('input[type="checkbox"]')?.checked).length;
    out.textContent = boxes.length
      ? `${ticked} of ${boxes.length} coming${rested ? ` · ${rested} rested` : ""}` : "";
  };
  list.addEventListener("change", update);
  new MutationObserver(update).observe(list, {
    childList: true, subtree: true, attributes: true, attributeFilter: ["class"],
  });
}
bindAvailCount("avail-list", "avail-count");
bindAvailCount("tournament-squad-list", "tournament-avail-count");

export {
  updateFairnessLabel, getRotationValue, selectSize, selectPeriods, tournamentSelectSize, buildMaxSubsOptions,
  selectSlots, tournamentSelectSlots, showAdvancedSlots, seasonMaxSubs,
};
