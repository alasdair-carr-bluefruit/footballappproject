import { api } from "./api.js";
import { state, ensureGameConfigs, displayPos, setPlanEditable, isAdvancedSlots } from "./state.js";
import { ensureAssistants, planOwnerChip, bindPlanOwnerChip } from "./plan-owner.js";
import { showScreen, enterManualAssignMode, openMatch, enterReviewView } from "./pitch.js";
import { selectSize, selectPeriods, updateFairnessLabel, getRotationValue, selectSlots, showAdvancedSlots, seasonMaxSubs, buildMaxSubsOptions } from "./setup-form.js";
import { showToast } from "./toast.js";
import { exportSpreadsheet } from "./share.js";
import { showGenerating, hideGenerating } from "./quotes.js";
import { renderTeamPill } from "./teams.js";
import { maybeIntro } from "./intros.js";

// ── Home screen ───────────────────────────────────────────────────────────────
async function loadHome() {
  setPlanEditable(true);  // no plan open; creating one is open to assistants too
  showScreen("screen-home");
  renderTeamPill("team-pill-home");
  const list = document.getElementById("match-list");
  list.innerHTML = "<li class='loading'>Loading…</li>";

  let matches;
  try {
    // The head coach's assistants ride along (cached) for the hand-over chip.
    [matches] = await Promise.all([api.getMatches(), ensureAssistants()]);
  } catch {
    // A connection failure (offline, or the server still spinning up) is NOT the
    // same as "no matches" — say so and offer a retry instead of a misleading
    // empty list.
    list.innerHTML = "<li class='empty-state'>Couldn't reach the server — check your connection.</li>";
    showToast("Connection lost — couldn't load your matches.", {
      actionLabel: "Retry", action: () => loadHome(),
    });
    return;
  }
  list.innerHTML = "";
  state.seasonMatches = matches;  // New Match pre-fills from the latest one

  if (matches.length === 0) {
    list.innerHTML = "<li class='empty-state'>No matches yet — tap New Match to start</li>";
    return;
  }

  matches.forEach(m => {
    const date = new Date(m.date + "T12:00:00");
    const dateStr = date.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
    const opponent = m.opponent || "Unknown opponent";
    const sizeBadge = `<span class="match-badge size-badge">${m.team_size || 5}v${m.team_size || 5}</span>`;

    let statusBadge = "";
    if (m.status === "completed") {
      const isHome = (m.home_away || "home") === "home";
      const ourG = m.our_goals || 0;
      const oppG = m.opponent_goals || 0;
      const homeScore = isHome ? ourG : oppG;
      const awayScore = isHome ? oppG : ourG;
      statusBadge = `<span class="match-badge match-badge-done">FT ${homeScore}–${awayScore}</span>`;
    } else if (m.status === "in_progress") {
      statusBadge = `<span class="match-badge match-badge-live">● Live</span>`;
    } else if (!m.has_rotation) {
      statusBadge = `<span class="match-badge">No rotation</span>`;
    }

    const li = document.createElement("li");
    li.className = "match-item";
    if (m.status === "completed") li.classList.add("match-item-done");
    // Planned matches can be re-edited (mirrors the tournament edit pencil); a
    // live/finished match's settings are frozen.
    // Edit/delete only on matches this coach may change (head coach: all; an
    // assistant: the ones they created) — the server's `can_edit`.
    const editBtn = m.status === "planned" && m.can_edit !== false
      ? `<button class="btn-icon match-edit" title="Edit match">✎</button>` : "";
    const deleteBtn = m.can_edit !== false
      ? `<button class="btn-icon match-delete" data-id="${m.id}" title="Delete match">✕</button>` : "";
    li.innerHTML = `
      <div class="match-item-main">
        <span class="match-item-date">${dateStr}</span>
        <span class="match-item-opponent">vs ${opponent}</span>
        ${sizeBadge}
        ${statusBadge}
        ${planOwnerChip("match", m)}
      </div>
      ${editBtn}
      ${deleteBtn}
    `;
    li.querySelector(".match-item-main").addEventListener("click", () => openMatch(m.id));
    bindPlanOwnerChip(li, "match", m, loadHome);
    li.querySelector(".match-edit")?.addEventListener("click", e => {
      e.stopPropagation();
      openEditMatch(m);
    });
    li.querySelector(".match-delete")?.addEventListener("click", async e => {
      e.stopPropagation();
      if (confirm(`Delete match vs ${opponent}?`)) {
        try {
          await api.deleteMatch(m.id);
          loadHome();
        } catch (err) {
          alert("Could not delete match: " + err.message);
        }
      }
    });
    list.appendChild(li);
  });
}

document.getElementById("btn-go-stats").addEventListener("click", loadStats);
document.getElementById("btn-home-back").addEventListener("click", () => showScreen("screen-landing"));

// ── New match screen ──────────────────────────────────────────────────────────
document.getElementById("btn-new-match-back").addEventListener("click", loadHome);

document.getElementById("btn-go-new-match").addEventListener("click", async () => {
  state.editingMatchId = null;
  document.getElementById("new-match-title").textContent = "New Match";
  document.getElementById("match-date").value = new Date().toISOString().split("T")[0];
  document.getElementById("opponent-input").value = "";
  document.getElementById("btn-generate").disabled = false;
  document.getElementById("btn-generate").textContent = "Generate Rotation ▶";

  await ensureGameConfigs();

  // Remember settings per team: start from this team's most recently created
  // match (server data, so it follows the team across devices and coaches);
  // a team's first match falls back to the 5v5 defaults.
  const matches = state.seasonMatches || await api.getMatches().catch(() => []);
  const last = matches.reduce((a, m) => (!a || m.id > a.id ? m : a), null);
  applyMatchSettings(last);
  showScreen("screen-new-match");
  maybeIntro("first-setup");
});

// Fill the setup form's match settings (not date/opponent/venue) from an
// existing match, or the defaults when `m` is null. `editing` = the form edits
// `m` itself (so its slot settings are kept even with the team switch off);
// otherwise `m` is just the last match, remembered only while the switch is on.
function applyMatchSettings(m, { editing = false } = {}) {
  selectSize(m?.team_size || 5);
  if (m) {
    selectPeriods(m.quarters === 2 ? 2 : 4);
    const formation = document.getElementById("formation-select");
    if ([...formation.options].some(o => o.value === m.formation)) formation.value = m.formation;
    document.getElementById("match-length").value = String(m.quarter_length_mins ?? 10);
  }
  const keepSlots = !!m && (editing || isAdvancedSlots());
  const spp = keepSlots ? (m.slots_per_period || 2) : 2;
  buildMaxSubsOptions(m?.team_size || 5, keepSlots ? m.max_subs : null, "match-max-subs");
  if (!keepSlots || m.max_subs == null) {
    // Default to the size's preset (buildMaxSubsOptions keeps a stale value otherwise).
    const preset = document.querySelector('#match-max-subs option[data-preset="1"]');
    if (preset) preset.selected = true;
  }
  selectSlots(spp);
  showAdvancedSlots("match-advanced-slots",
    editing && !!m && ((m.slots_per_period || 2) !== 2 || m.max_subs != null));
  document.getElementById("match-show-timer").checked = m ? m.show_timer !== 0 : true;
  document.getElementById("match-share-gk").checked = m ? m.share_gk !== 0 : true;
  const fairness = m?.fairness_value || 0;
  document.getElementById("fairness-slider").value = fairness;
  updateFairnessLabel(fairness);
  const rot = String(m?.rotation_intensity ?? 100);
  const rotRadio = document.querySelector(`input[name="rotation"][value="${rot}"]`)
    || document.querySelector('input[name="rotation"][value="100"]');
  if (rotRadio) rotRadio.checked = true;
}

// Edit a planned match — reopen the setup form pre-filled (mirrors the tournament
// edit pencil). On Generate/Manual the match is updated in place, then re-planned.
async function openEditMatch(m) {
  await ensureGameConfigs();
  state.editingMatchId = m.id;
  document.getElementById("new-match-title").textContent = "Edit Match";
  document.getElementById("match-date").value = m.date;
  document.getElementById("opponent-input").value = m.opponent || "";

  state.selectedHomeAway = m.home_away || "home";
  document.querySelectorAll(".ha-btn").forEach(b =>
    b.classList.toggle("active", b.dataset.ha === state.selectedHomeAway));

  applyMatchSettings(m, { editing: true });

  document.getElementById("btn-generate").disabled = false;
  document.getElementById("btn-generate").textContent = "Generate Rotation ▶";
  showScreen("screen-new-match");
}

document.getElementById("home-away-picker").addEventListener("click", e => {
  const btn = e.target.closest(".ha-btn");
  if (!btn) return;
  state.selectedHomeAway = btn.dataset.ha;
  document.querySelectorAll(".ha-btn").forEach(b => b.classList.toggle("active", b === btn));
});

// Step 1: Config form → player selection screen
document.getElementById("btn-select-players").addEventListener("click", async () => {
  const date = document.getElementById("match-date").value || new Date().toISOString().split("T")[0];
  const opponent = document.getElementById("opponent-input").value.trim();
  const formation = document.getElementById("formation-select").value;
  const fairnessVal = parseInt(document.getElementById("fairness-slider").value);
  const fairness = fairnessVal <= 15 ? "equal" : "competitive";
  const rotation_intensity = getRotationValue();
  const halves = state.selectedPeriods === 2;
  const lengthDefault = halves ? 30 : 10;
  const maxLen = halves ? 45 : 22.5;
  const lengthVal = parseFloat(document.getElementById("match-length").value);
  if (Number.isFinite(lengthVal) && lengthVal > maxLen) {
    alert(`Minutes per ${halves ? "half" : "quarter"} can't be more than ${maxLen}.`);
    document.getElementById("match-length").focus();
    return;
  }
  const quarter_length_mins = Number.isFinite(lengthVal) && lengthVal > 0 ? lengthVal : lengthDefault;
  const show_timer = document.getElementById("match-show-timer").checked ? 1 : 0;
  const share_gk = document.getElementById("match-share-gk").checked ? 1 : 0;

  state.pendingMatchConfig = {
    date, opponent, team_size: state.selectedSize, formation,
    fairness, fairness_value: fairnessVal, rotation_intensity,
    share_gk,
    home_away: state.selectedHomeAway,
    quarters: state.selectedPeriods,
    quarter_length_mins,
    show_timer,
    slots_per_period: state.selectedSpp || 2,
    max_subs: seasonMaxSubs(),
  };

  const players = await api.getPlayers().catch(() => []);
  const list = document.getElementById("avail-list");
  list.innerHTML = "";
  players.forEach(p => {
    const li = document.createElement("li");
    li.className = "avail-item";
    li.innerHTML = `
      <label class="avail-label">
        <input type="checkbox" value="${p.id}" checked />
        <span class="avail-name">${p.name}</span>
        <span class="avail-reason" hidden>
          <button type="button" class="reason-chip active" data-reason="unavailable">Unavailable</button>
          <button type="button" class="reason-chip" data-reason="rested">Rested</button>
        </span>
      </label>
    `;
    list.appendChild(li);
  });

  showScreen("screen-match-squad");
  maybeIntro("first-rested");  // season only: tournaments have no "rested"
});

// Not coming → why? Unavailable (ill, away) owes nothing later; Rested (the
// coach's choice) is owed time in later matches — see Season Stats "Balance".
document.getElementById("avail-list").addEventListener("change", e => {
  const cb = e.target.closest('input[type="checkbox"]');
  if (!cb) return;
  const reason = cb.closest(".avail-item").querySelector(".avail-reason");
  if (reason) reason.hidden = cb.checked;
});
document.getElementById("avail-list").addEventListener("click", e => {
  const chip = e.target.closest(".reason-chip");
  if (!chip) return;
  e.preventDefault(); // chips sit inside the row's <label>: don't re-tick the player
  chip.parentElement.querySelectorAll(".reason-chip").forEach(c => c.classList.toggle("active", c === chip));
});

function restedIds() {
  return [...document.querySelectorAll("#avail-list .avail-item")]
    .filter(li => !li.querySelector("input").checked
      && li.querySelector('.reason-chip.active[data-reason="rested"]'))
    .map(li => parseInt(li.querySelector("input").value));
}

// Back from player selection to config
document.getElementById("btn-match-squad-back").addEventListener("click", () => {
  showScreen("screen-new-match");
});

// Create a new match, or update the one being edited, and return its id.
async function persistMatchConfig() {
  if (state.editingMatchId) {
    await api.updateMatch(state.editingMatchId, state.pendingMatchConfig);
    return state.editingMatchId;
  }
  const match = await api.createMatch(state.pendingMatchConfig);
  return match.id;
}

// Step 2: Generate with selected players
document.getElementById("btn-generate").addEventListener("click", async () => {
  const btn = document.getElementById("btn-generate");
  btn.disabled = true;
  btn.textContent = "Generating…";
  showGenerating();

  const selectedIds = [...document.querySelectorAll('#avail-list input[type="checkbox"]:checked')].map(
    cb => parseInt(cb.value)
  );

  try {
    const matchId = await persistMatchConfig();
    const data = await api.generateRotation(matchId, {
      available_player_ids: selectedIds, rested_player_ids: restedIds(),
    });
    state.editingMatchId = null;
    btn.disabled = false;
    btn.textContent = "Generate Rotation ▶";
    hideGenerating();
    enterReviewView(data);
  } catch (err) {
    hideGenerating();
    alert("Error: " + err.message);
    btn.disabled = false;
    btn.textContent = "Generate Rotation ▶";
  }
});

// Manual slot assignment — blank rotation, all slots empty, tinkering mode on.
// The button opens an explainer first (manual mode turns off fair rotation), and
// only the explainer's confirm actually creates the blank plan.
const manualOverlay = () => document.getElementById("manual-mode-overlay");

document.getElementById("btn-manual-slots").addEventListener("click", () => {
  manualOverlay().hidden = false;
});
document.getElementById("btn-manual-mode-cancel").addEventListener("click", () => {
  manualOverlay().hidden = true;
});
document.getElementById("btn-manual-mode-confirm").addEventListener("click", startManualPlan);

async function startManualPlan() {
  manualOverlay().hidden = true;
  const btn = document.getElementById("btn-manual-slots");
  btn.disabled = true;
  btn.textContent = "Setting up…";

  const selectedIds = [...document.querySelectorAll('#avail-list input[type="checkbox"]:checked')].map(
    cb => parseInt(cb.value)
  );

  try {
    const matchId = await persistMatchConfig();
    const data = await api.blankRotation(matchId, {
      available_player_ids: selectedIds, rested_player_ids: restedIds(),
    });
    state.editingMatchId = null;
    btn.disabled = false;
    btn.textContent = "Manually create plan";
    enterManualAssignMode(data);
  } catch (err) {
    alert("Error: " + err.message);
    btn.disabled = false;
    btn.textContent = "Manually create plan";
  }
}

// Prevent actual form submission
document.getElementById("new-match-form").addEventListener("submit", e => e.preventDefault());

// ── Stats screen ──────────────────────────────────────────────────────────────
document.getElementById("btn-stats-back").addEventListener("click", loadHome);
document.getElementById("btn-export-stats").addEventListener("click", () =>
  exportSpreadsheet("/matches/export/season.xlsx", { fallbackName: "season-stats.xlsx", title: "Season Stats" }),
);

async function loadStats() {
  showScreen("screen-stats");
  const list = document.getElementById("stats-list");
  list.innerHTML = "<li class='loading'>Loading…</li>";
  document.getElementById("btn-export-stats").hidden = true;

  const [stats, owed] = await Promise.all([
    api.getSeasonStats().catch(() => []),
    api.getOwedTime().catch(() => []),
  ]);
  const owedById = Object.fromEntries(owed.map(o => [o.player_id, o]));
  list.innerHTML = "";

  if (stats.length === 0) {
    list.innerHTML = "<li class='empty-state'>No stats yet — play some matches first</li>";
    return;
  }
  document.getElementById("btn-export-stats").hidden = false;

  const header = document.createElement("li");
  header.className = "stats-header";
  header.innerHTML = `
    <span class="stats-name">Player</span>
    <span class="stats-col">Matches</span>
    <span class="stats-col">Slots</span>
    <span class="stats-col">Goals</span>
    <span class="stats-col" title="Minutes behind their fair share across finished Equal-play matches">Balance</span>
  `;
  list.appendChild(header);

  stats.forEach(s => {
    const li = document.createElement("li");
    li.className = "stats-row stats-row-tap";
    li.innerHTML = `
      <span class="stats-name">${s.name}</span>
      <span class="stats-col">${s.matches_available}</span>
      <span class="stats-col">${s.slots_played}</span>
      <span class="stats-col">${s.goals || "–"}</span>
      ${balanceCell(owedById[s.id])}
      <span class="stats-chevron">›</span>
    `;
    li.addEventListener("click", () => loadPlayerHistory(s.id, s.name, owedById[s.id]));
    list.appendChild(li);
  });
}

// Advisory season fairness (never automatic, owner 2026-11-24): minutes a player
// is behind their fair share across finished Equal-play season matches (rested
// players count, unavailable ones don't). Lives here, not on the planning
// screens (owner 2026-12-04): a look back, not a nag while picking a team.
function balanceCell(o) {
  return o
    ? `<span class="stats-col stats-behind">−${o.owed_mins}′</span>`
    : `<span class="stats-col stats-level" title="Level: at their fair share">–</span>`;
}

// ── Player history screen ─────────────────────────────────────────────────────
document.getElementById("btn-history-back").addEventListener("click", loadStats);

async function loadPlayerHistory(playerId, playerName, owed = null) {
  showScreen("screen-player-history");
  document.getElementById("history-player-name").textContent = playerName;
  document.getElementById("history-totals").innerHTML = "<div class='loading'>Loading…</div>";
  document.getElementById("history-list").innerHTML = "";

  const data = await api.getPlayerHistory(playerId).catch(() => null);
  if (!data) {
    document.getElementById("history-totals").innerHTML = "<div class='empty-state'>Could not load history</div>";
    return;
  }

  const t = data.totals;
  const posEntries = Object.entries(t.positions).filter(([, n]) => n > 0);
  const posHtml = posEntries.map(([pos, n]) =>
    `<span class="history-pos-badge pos-${pos.toLowerCase()}">${displayPos(pos)} ×${n}</span>`
  ).join("");

  document.getElementById("history-totals").innerHTML = `
    <div class="history-total-grid">
      <div class="history-stat"><span class="history-stat-val">${t.matches_available}</span><span class="history-stat-lbl">Matches</span></div>
      <div class="history-stat"><span class="history-stat-val">${t.slots_played}</span><span class="history-stat-lbl">Slots</span></div>
      <div class="history-stat"><span class="history-stat-val">${t.goals}</span><span class="history-stat-lbl">Goals</span></div>
      <div class="history-stat"><span class="history-stat-val${owed ? " stats-behind" : ""}">${owed ? `−${owed.owed_mins}′` : "Level"}</span><span class="history-stat-lbl">Balance</span></div>
    </div>
    ${owed ? `<p class="history-balance-note">Behind their fair share across earlier matches${owed.rested ? `, rested ${owed.rested}×` : ""}. Tinker more time their way next match if you like.</p>` : ""}
    ${posHtml ? `<div class="history-pos-row">${posHtml}</div>` : ""}
  `;

  const list = document.getElementById("history-list");
  if (data.matches.length === 0) {
    list.innerHTML = "<li class='empty-state'>No matches played yet</li>";
    return;
  }

  data.matches.forEach(m => {
    const date = new Date(m.date + "T12:00:00");
    const dateStr = date.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
    const posChips = m.positions.map(pos =>
      `<span class="slot-chip pos-${pos.toLowerCase()}">${displayPos(pos)}</span>`
    ).join("");
    const goalsHtml = m.goals > 0 ? `<span class="history-match-goals">⚽ ${m.goals}</span>` : "";

    const li = document.createElement("li");
    li.className = "history-match-row";
    li.innerHTML = `
      <div class="history-match-header">
        <span class="history-match-date">${dateStr}</span>
        <span class="history-match-opp">vs ${m.opponent}</span>
        ${goalsHtml}
        <span class="history-match-slots">${m.slots_played} slot${m.slots_played !== 1 ? "s" : ""}</span>
      </div>
      <div class="history-match-pos">${posChips || "<span class='history-bench'>Did not play</span>"}</div>
    `;
    list.appendChild(li);
  });
}

export { loadHome };
