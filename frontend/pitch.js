import { api, setLostControlHandler } from "./api.js";
import { state, refreshShirtNumbers, displayPos, can, setPlanEditable, picksAllow, picksLabel, posType, slotsPerPeriod, isPeriodStart, slotsReadout } from "./state.js";
import { loadHome } from "./season.js";
import { loadTournamentLobby, enterTournamentReview } from "./tournament.js";
import { showToast, withSaveToast } from "./toast.js";
import { renderReviewMark } from "./plan-owner.js";
import { maybeIntro } from "./intros.js";
import { BRAND, chalkAlpha, matchdayAlpha } from "./brand.js";

// NOTE on circular imports: pitch.js needs to navigate back into season.js
// (loadHome) and tournament.js (loadTournamentLobby) after a match ends or
// the coach backs out, while season.js/tournament.js both need to call INTO
// pitch.js (enterPitchView/openMatch) to display a match. This is a genuine
// mutual dependency, not an accident. It's safe because every cross-reference
// here is to a hoisted `function`/`async function` declaration, and every
// call happens inside an event listener or async handler — never at
// synchronous module top-level — so both sides are always fully loaded by
// the time either function actually runs.

// ── Formation layout helpers (pitch rendering only — NOT used by the
// season/tournament setup-form dropdowns, which build from `gameConfigs`) ──
function parseFormation(notation) {
  const [d, m, f] = notation.split("-").map(Number);
  return { defense: d, midfield: m, forward: f };
}

const DEF_KEYS = { 1: ["CB"], 2: ["CB","CB2"], 3: ["LB","CB","RB"], 4: ["LB","CB","CB2","RB"] };
const MID_KEYS = { 1: ["CM"], 2: ["LM","RM"], 3: ["LM","CM","RM"], 4: ["LM","CM","CM2","RM"], 5: ["LM","CM","CM2","RM","CAM"] };
const FWD_KEYS = { 1: ["CF"], 2: ["CF","CF2"], 3: ["LW","CF","RW"] };
const _DEF_SET = new Set(["LB","CB","CB2","RB"]);
const _MID_SET = new Set(["LM","CM","CM2","RM","CAM"]);
const _FWD_SET = new Set(["LW","CF","CF2","RW"]);

function formationPositions(notation) {
  const { defense, midfield, forward } = parseFormation(notation);
  return [...(DEF_KEYS[defense] || []), ...(MID_KEYS[midfield] || []), ...(FWD_KEYS[forward] || [])];
}

// The grid's row order for a formation: GK first, then each outfield position,
// paired with the band that colours it. Shared by the on-screen review grid and
// the shareable plan image (plan-image.js) so the two can't drift.
function positionRows(notation) {
  return ["GK", ...formationPositions(notation)].map(key => ({ key, band: normalizePos(key) }));
}

function normalizePos(pos) {
  if (_DEF_SET.has(pos)) return "DEF";
  if (_MID_SET.has(pos)) return "MID";
  if (_FWD_SET.has(pos)) return "FWD";
  return pos;
}

// Returns true if this player's shirt number is shared and they are the LATER entry
// (i.e. the "duplicate" — their number shows in red)
function isShirtConflict(name) {
  const num = state.shirtNumbers[name];
  if (num == null) return false;
  const allNames = Object.keys(state.shirtNumbers);
  const firstOwner = allNames.find(n => state.shirtNumbers[n] === num);
  return firstOwner !== name;
}

function slotCountForPlayer(playerName, md = state.matchData) {
  if (!md) return 0;
  return md.slots.filter(s => Object.values(s.lineup).some(p => p.name === playerName)).length;
}

// ── Plan grid (shared by the full-time report and the "Review the plan" screen)
// A player-row grid: one row per player, a chip per slot showing the position
// they play (or bench "–"), plus a per-player slot total and a skill-total row.
// Parameterised by `md` so the tournament review can stack one grid per match.
function planGridData(md) {
  const totalSlots = md.slots.length;
  const allPlayers = [
    ...Object.values(md.slots[0].lineup),
    ...md.slots[0].bench,
  ];
  // De-dupe by name (a player can appear in both lineup and bench across slots,
  // but slot 0's lineup+bench already covers everyone exactly once).
  const seen = new Set();
  const players = allPlayers.filter(p => (seen.has(p.name) ? false : seen.add(p.name)));
  players.sort((a, b) => a.name.localeCompare(b.name));

  const perSlot = {};
  players.forEach(p => { perSlot[p.name] = Array(totalSlots).fill(null); });
  md.slots.forEach(slot => {
    Object.entries(slot.lineup).forEach(([pos, p]) => {
      if (perSlot[p.name]) perSlot[p.name][slot.slot_index] = pos; // raw slot key (LB, CM2…)
    });
  });

  const slotLabels = [];
  for (let i = 0; i < totalSlots; i++) slotLabels.push(periodLabel(i, md).label);
  return { players, perSlot, slotLabels, totalSlots };
}

// Players significantly under-slotted — flags bug #3. Compared against the FAIR
// SHARE (floor of total on-pitch slots ÷ squad), NOT the busiest player: a
// specialist keeper who plays every slot must not drag every outfielder into a
// false "under-slotted" alarm. The engine guarantees ~floor(total/n)-1 each, so
// anything below that (< fairShare-1) is a genuine shortfall.
function underSlotted(md = state.matchData) {
  const { players } = planGridData(md);
  const n = players.length;
  if (!n) return { items: [], fairShare: 0 };
  const totalPlayerSlots = md.slots.reduce((sum, s) => sum + Object.keys(s.lineup).length, 0);
  const fairShare = Math.floor(totalPlayerSlots / n);
  const counts = players.map(p => ({ name: p.name, count: slotCountForPlayer(p.name, md) }));
  return { items: counts.filter(c => c.count < fairShare - 1), fairShare };
}

// ── Plan flags ────────────────────────────────────────────────────────────────
// Three things a coach should see before kick-off, derived from the plan the API
// returned. Mirrors `backend/algorithm/validator.soft_warnings` — the backend
// copy is the tested domain rule and the persisted record, this one exists
// because the UI needs structured, per-player data (which rows to mark, which
// chips to outline), not prose. Keep these in step with validator.py if you
// change them: MAX_BENCH_STREAK / MIN_NOTABLE_SPREAD / slot_spread_tolerance().
const MAX_BENCH_STREAK = 2;    // more than this many slots in a row on the bench…
// …scaled to one full period off when a period has more slots (validator.bench_streak_limit).
const benchStreakLimit = md => Math.max(MAX_BENCH_STREAK, slotsPerPeriod(md));
const MIN_NOTABLE_SPREAD = 2;  // most-used minus least-used, in slots
const EQUAL_FAIRNESS_MAX = 15; // slider at or below this = the coach wants equal play

// How wide a game-time gap the slider says the coach is asking for. Equal → 1;
// widens towards competitive, and scales with match length so a 4-slot 9v9 isn't
// held to a stricter standard than an 8-slot quarters match.
function slotSpreadTolerance(fairnessValue, totalSlots) {
  if (fairnessValue <= EQUAL_FAIRNESS_MAX) return 1;
  const reach = Math.max(1, Math.floor(totalSlots / 3));
  const frac = (Math.min(100, fairnessValue) - EQUAL_FAIRNESS_MAX) / (100 - EQUAL_FAIRNESS_MAX);
  return 1 + Math.max(1, Math.round(frac * reach));
}

// The player who keeps goal in every slot, if there is one. Mirrors
// `validator._always_in_goal` — keep the two in step.
function alwaysInGoal(md) {
  const names = new Set(md.slots.map(s => s.lineup.GK?.name));
  return names.size === 1 && !names.has(undefined) ? [...names][0] : null;
}

function planFlags(md = state.matchData) {
  const { players, perSlot, slotLabels, totalSlots } = planGridData(md);
  const empty = { outOfPos: [], benched: [], spread: null, names: new Set(), any: false };
  if (!players.length) return empty;

  // 1. Out of position — a player used in a type they didn't pick. An empty
  //    picks list means "happy anywhere", so it never flags.
  const outOfPos = [];
  players.forEach(p => {
    const prefs = p.preferred_positions || [];
    if (!prefs.length) return;
    const counts = {};
    perSlot[p.name].forEach(pos => {
      if (pos && !picksAllow(prefs, pos)) counts[posType(pos)] = (counts[posType(pos)] || 0) + 1;
    });
    Object.entries(counts).sort().forEach(([pos, count]) => {
      outOfPos.push({ name: p.name, pos, count, prefs });
    });
  });

  // 2. Long bench spell — an unbroken run of more than MAX_BENCH_STREAK slots off.
  const benched = [];
  players.forEach(p => {
    const on = perSlot[p.name];
    let streak = 0, longest = 0, start = 0;
    on.forEach((pos, i) => {
      if (pos) { streak = 0; return; }
      streak += 1;
      if (streak > longest) { longest = streak; start = i - streak + 1; }
    });
    if (longest > benchStreakLimit(md)) {
      benched.push({
        name: p.name, streak: longest,
        from: slotLabels[start], to: slotLabels[start + longest - 1],
      });
    }
  });

  // 3. Game-time gap between the most- and least-used player. Reported in one of
  //    two tones: over what the slider asked for it's a warning; within it, on a
  //    competitive setting, it's the cost of a choice the coach already made.
  const counts = players.map(p => ({ name: p.name, count: slotCountForPlayer(p.name, md) }));
  // A keeper who is in goal for every slot plays more than everyone else BY
  // DESIGN — the coach turned "Rotate keeper?" off, or the squad is too small to
  // cover goal while they rest. Measuring the gap against them turns that
  // deliberate choice into a warning about a plan nobody can improve. The
  // fewest-used side is untouched: a child short of game time still matters.
  const keeper = alwaysInGoal(md);
  const field = keeper ? counts.filter(c => c.name !== keeper) : counts;
  const most = Math.max(...(field.length ? field : counts).map(c => c.count));
  const fewest = Math.min(...counts.map(c => c.count));
  const gap = most - fewest;
  const fairnessValue = md.match.fairness_value ?? 0;
  const spread = gap >= MIN_NOTABLE_SPREAD
    ? {
        gap, most, fewest, totalSlots,
        short: counts.filter(c => c.count === fewest).map(c => c.name),
        expected: gap <= slotSpreadTolerance(fairnessValue, totalSlots),
      }
    : null;

  const names = new Set([
    ...outOfPos.map(o => o.name),
    ...benched.map(b => b.name),
    ...(spread ? spread.short : []),
  ]);
  // "info" when the only thing to report is a gap the coach asked for — the
  // banner then states a consequence rather than raising an alarm.
  const level = (outOfPos.length || benched.length || (spread && !spread.expected))
    ? "warn"
    : "info";
  return { outOfPos, benched, spread, names, level, any: names.size > 0 };
}

// Coach-facing lines for the warning banner. Deliberately plain and specific —
// no "violation", no scolding: the coach may well have meant to do this (a
// competitive plan is a legitimate choice), they just need to see it.
// Past this many out-of-position lines the banner stops being a warning and
// starts being a wall the coach scrolls past. A squeezed squad can produce one
// line per player; the rest are summarised in a single trailing line.
const MAX_OFF_PREF_LINES = 3;

function _andList(items) {
  if (items.length <= 1) return items.join("");
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

function planFlagLines(flags) {
  // One line per player, not per player+position.
  const byPlayer = new Map();
  flags.outOfPos.forEach(o => {
    if (!byPlayer.has(o.name)) byPlayer.set(o.name, { count: 0, positions: [], prefs: o.prefs });
    const entry = byPlayer.get(o.name);
    entry.count += o.count;
    entry.positions.push(displayPos(o.pos));
  });
  // Longest-running problems first, so a capped list keeps the worst offenders.
  const offPref = [...byPlayer.entries()]
    .sort((a, b) => b[1].count - a[1].count)
    .map(([name, { count, positions, prefs }]) =>
      `<b>${name}</b> plays ${_andList(positions)} for ${count} slot${count !== 1 ? "s" : ""} — picked ${_andList(picksLabel(prefs).map(displayPos))}`
    );
  const lines = offPref.slice(0, MAX_OFF_PREF_LINES);
  if (offPref.length > lines.length) {
    lines.push(
      `<span class="review-warning-more">+${offPref.length - lines.length} more out of position — dashed cells in the grid below</span>`
    );

  }

  // One line per streak LENGTH, not per player, and without the slot range: the
  // coach wants to know who's sitting too long, not to audit which periods —
  // the grid below already shows that, and a line each turned the banner into a
  // wall of text on exactly the squads that have the most to read.
  const byStreak = new Map();
  flags.benched.forEach(b => {
    if (!byStreak.has(b.streak)) byStreak.set(b.streak, []);
    byStreak.get(b.streak).push(b.name);
  });
  [...byStreak.entries()].sort((a, b) => b[0] - a[0]).forEach(([streak, names]) => {
    const who = `<b>${_andList(names)}</b>`;
    const verb = names.length === 1 ? "sits" : "each sit";
    lines.push(`${who} ${verb} out ${streak} slots in a row`);
  });

  if (flags.spread) {
    const s = flags.spread;
    const who = `<b>${_andList(s.short)}</b> play${s.short.length === 1 ? "s" : ""} ${s.fewest} of ${s.totalSlots} slots`;
    lines.push(s.expected
      // The coach moved the slider here on purpose — state the cost, don't scold.
      ? `<span class="review-warning-expected">As you'd expect on a competitive plan: ${who}, a ${s.gap}-slot gap to the most-used player (${s.most}).</span>`
      : `${who} — a ${s.gap}-slot gap to the most-used player (${s.most})`);
  }
  return lines;
}

// Renders the flags into `el` (a .review-warning container). Returns true if
// anything was shown. Shared by the season review screen and each tournament
// review card so the two flows can't drift.
//
// `tinkered` sets the volume. A plan straight out of the engine is its best
// effort — it has already spread goal periods, broken the bench runs it could
// break and kept game time level — so anything left is usually the squad's
// arithmetic rather than a mistake, and a loud ⚠ there just trains coaches to
// scroll past. Once the coach has moved players themselves, the same facts are
// worth raising properly: that's the edit that can quietly cost a child minutes.
function renderPlanFlags(el, flags, { compact = false, tinkered = false } = {}) {
  const lines = planFlagLines(flags);
  if (!lines.length) { el.hidden = true; el.innerHTML = ""; return false; }
  const expected = flags.level === "info";
  const quiet = expected || !tinkered;
  const count = `${lines.length} thing${lines.length !== 1 ? "s" : ""}`;
  const head = expected
    ? "Competitive plan — how the time falls"
    : compact
      ? (quiet ? `${count} to know` : `⚠ ${count} to check`)
      : (quiet ? "Worth knowing before kick-off" : "⚠ Worth a look before kick-off");
  el.classList.toggle("review-warning-info", quiet);
  // The "why" only belongs on the warning tone, and only on the full-size
  // banner — on a quiet card it would read as a rebuke for a plan the coach
  // hasn't touched, and on a stacked tournament card it would repeat per match.
  const why = (!quiet && !compact)
    ? `<span class="review-warning-why">The FA lists lack of playing time as the number one reason children drop out of football.</span>`
    : "";
  el.innerHTML = `<span class="review-warning-head">${head}</span>` +
    lines.map(l => `<span class="review-warning-item">${l}</span>`).join("") + why;
  el.hidden = false;
  return true;
}

// Fills `listEl` (a <ul>) with the per-player grid for `md`. Options:
//   underSlotted: Set<name> — rows to flag with a ⚠ marker
//   markChanges:  bool       — highlight chips where the position changed vs the
//                              previous slot (a sub-in/out or a positional move)
function buildPlanGrid(listEl, md = state.matchData, opts = {}) {
  const { players, perSlot, slotLabels } = planGridData(md);
  const flagged = opts.underSlotted || new Set();

  players.forEach(({ name, preferred_positions }) => {
    const slots = perSlot[name];
    const count = slots.filter(Boolean).length;
    const goals = state.goalCounts[name] || 0;
    const prefs = preferred_positions || [];

    const chipsHtml = slots.map((pos, i) => {
      const key = x => (x ? posType(x) : null);
      const changed = opts.markChanges && i > 0 && key(pos) !== key(slots[i - 1]) ? " chip-changed" : "";
      if (!pos) return `<span class="slot-chip bench${changed}" title="${slotLabels[i]}">–</span>`;
      const offPref = !picksAllow(prefs, pos) ? " chip-offpref" : "";
      const note = offPref ? ` — not a position ${name} picked` : "";
      return `<span class="slot-chip pos-${normalizePos(pos).toLowerCase()}${changed}${offPref}" title="${slotLabels[i]}: ${displayPos(pos)}${note}">
        <span class="chip-quarter">${slotLabels[i]}</span>
        <span class="chip-pos">${displayPos(pos)}</span>
      </span>`;
    }).join("");

    const goalHtml = goals > 0 ? `<span class="report-goals">⚽ ${goals}</span>` : "";
    const isUnder = flagged.has(name);
    const warnMark = isUnder ? `<span class="report-under-mark" title="Fewer slots than most players">⚠</span>` : "";

    const li = document.createElement("li");
    li.className = "report-row" + (isUnder ? " report-row-under" : "");
    li.innerHTML = `
      <div class="report-name-row">
        <span class="report-name">${warnMark}${name}</span>
        ${goalHtml}
        <span class="report-slots">${count} slot${count !== 1 ? "s" : ""}</span>
      </div>
      <div class="slot-chips">${chipsHtml}</div>
    `;
    listEl.appendChild(li);
  });

  // Skill totals row (hidden unless the coach turned on "Show skill balance")
  if (!state.showSkillRow) return;
  const skillLi = document.createElement("li");
  skillLi.className = "report-row report-row-skill";
  const skillChipsHtml = md.slots.map((slot, i) =>
    `<span class="slot-chip skill-chip" title="${slotLabels[i]}: skill ${slot.skill_total ?? "?"}">
      <span class="chip-quarter">${slotLabels[i]}</span>
      <span class="chip-pos">${slot.skill_total ?? "?"}</span>
    </span>`
  ).join("");
  skillLi.innerHTML = `
    <div class="report-name-row">
      <span class="report-name">Skill total</span>
    </div>
    <div class="slot-chips">${skillChipsHtml}</div>
  `;
  listEl.appendChild(skillLi);
}

// A player's short token label: the full name if it's ≤4 characters (short
// enough to squeeze into the circle / grid cell), otherwise the first 3
// letters. Shared by the pitch avatars and the position grid.
function abbrevName(name) {
  return (name.length <= 4 ? name : name.slice(0, 3)).toUpperCase();
}

// The compact token shown for a player in the position grid — shirt number if
// set, else the abbreviated name (matches the pitch avatars the coach reads).
function playerToken(name) {
  const num = state.shirtNumbers[name];
  return num != null ? String(num) : abbrevName(name);
}

// Compact POSITION-row grid for the "Review the plan" screen: one row per
// formation position (+GK), a column per slot, each cell the player token who
// fills it. Rows = team size (fixed), so it stays compact no matter how big the
// squad is — unlike the per-player report grid. Plus a per-slot skill row.
// `containerEl` is a block element; we build a CSS grid inside it.
function buildPositionGrid(containerEl, md = state.matchData, opts = {}) {
  const formation = md.match.formation || "1-2-1";
  const positions = positionRows(formation).map(r => r.key);
  const { slotLabels } = planGridData(md);
  const flagged = opts.underSlotted || new Set();

  const cell = (cls, text, title) => {
    const el = document.createElement("span");
    el.className = cls;
    el.textContent = text;
    if (title) el.title = title;
    return el;
  };

  // Grid cells show first names; a shared first name gets the surname initial.
  const allNames = [...new Set(md.slots.flatMap(sl => Object.values(sl.lineup).map(p => p.name)))];
  const firstOf = n => n.trim().split(/\s+/)[0];
  const gridName = n => {
    const first = firstOf(n);
    const clash = allNames.some(o => o !== n && firstOf(o) === first);
    const rest = n.trim().split(/\s+/).slice(1).join(" ");
    return clash && rest ? `${first} ${rest[0]}` : first;
  };

  // Split into stacked grids of whole periods, at most 4 columns (planChunk), so
  // an 8-slot quarters match reads as two 4-column tables (Q1a–Q2b / Q3a–Q4b)
  // instead of one cramped 8-column strip. A 4-slot (halves) match stays single.
  const CHUNK = planChunk(md);
  const readout = planSlotsReadout(md);
  if (readout) {
    const p = document.createElement("p");
    p.className = "plan-slots-readout";
    p.textContent = readout + " ";
    const beta = document.createElement("span");
    beta.className = "beta-tag";
    beta.textContent = "Beta";
    p.appendChild(beta);
    containerEl.appendChild(p);
  }
  for (let start = 0; start < md.slots.length; start += CHUNK) {
    const end = Math.min(start + CHUNK, md.slots.length);
    const cols = end - start;

    const grid = document.createElement("div");
    grid.className = start === 0 ? "plan-grid" : "plan-grid plan-grid-stacked";
    grid.style.gridTemplateColumns = `minmax(30px, auto) repeat(${cols}, minmax(0, 1fr))`;

    // Header: blank corner + slot labels for this chunk. When onSlotSelect is
    // given (the review screen), each header is a tap target for whole-slot swaps.
    grid.appendChild(cell("plan-corner", ""));
    for (let i = start; i < end; i++) {
      const selected = opts.selectedSlot === i ? " plan-head-selected" : "";
      const selectable = opts.onSlotSelect ? " plan-head-selectable" : "";
      // Plain-language header: "Q1" over "start" / "mid" (the half-way sub).
      const head = cell(`plan-cell plan-head${selectable}${selected}`, "");
      const sub = slotSubLabel(i, md);
      head.innerHTML = `${periodLabel(i, md).period}${sub ? `<small class="plan-head-sub">${sub}</small>` : ""}`;
      if (opts.onSlotSelect) {
        head.title = "Tap to swap this whole quarter";
        head.addEventListener("click", () => opts.onSlotSelect(i));
      }
      grid.appendChild(head);
    }

    // One row per position.
    positions.forEach(posKey => {
      const band = normalizePos(posKey).toLowerCase();
      grid.appendChild(cell(`plan-rowlabel pos-${band}`, displayPos(posKey)));
      for (let i = start; i < end; i++) {
        const p = md.slots[i].lineup[posKey];
        if (!p) { grid.appendChild(cell("plan-cell plan-empty", "·")); continue; }
        // Compare across the full plan (incl. the chunk boundary) so a sub at the
        // start of a chunk still flags as changed.
        const prev = i > 0 ? md.slots[i - 1].lineup[posKey]?.name : p.name;
        const changed = opts.markChanges && i > 0 && prev !== p.name ? " chip-changed" : "";
        const under = flagged.has(p.name) ? " under" : "";
        const prefs = p.preferred_positions || [];
        const offPref = !picksAllow(prefs, posKey) ? " chip-offpref" : "";
        const editable = !!opts.onCellSwap;
        const title = editable
          ? `Tap to swap ${p.name}`
          : offPref ? `${p.name} — ${displayPos(posKey)} isn't a position they picked` : p.name;
        const cellEl = cell(`plan-cell pos-${band}${changed}${under}${offPref}${editable ? " plan-cell-editable" : ""}`, gridName(p.name), title);
        if (editable) cellEl.addEventListener("click", () => opts.onCellSwap(i, posKey, p.name));
        grid.appendChild(cellEl);
      }
    });

    // Skill-total row — behind the review screen's "Show skill balance" toggle.
    if (state.showSkillRow) {
      grid.appendChild(cell("plan-rowlabel plan-skill-label", "⚡"));
      for (let i = start; i < end; i++) grid.appendChild(cell("plan-cell plan-skill", String(md.slots[i].skill_total ?? "?")));
    }

    containerEl.appendChild(grid);
  }
}

// Wrapping "slots per player" strip — preserves the fairness overview the report
// grid gave, but compact (wraps instead of one row each). Under-slotted flagged.
function buildCountsStrip(md, flagged) {
  const { players } = planGridData(md);
  const counts = players
    .map(p => ({ name: p.name, count: slotCountForPlayer(p.name, md) }))
    .sort((a, b) => b.count - a.count);
  const wrap = document.createElement("div");
  wrap.className = "plan-counts";
  wrap.innerHTML = `<span class="plan-counts-title">Slots per player</span>` +
    counts.map(c =>
      `<span class="plan-count-chip${flagged.has(c.name) ? " under" : ""}">${c.name} <b>${c.count}</b></span>`
    ).join("");
  return wrap;
}

// ── Pitch helpers ─────────────────────────────────────────────────────────────
function slotObj(slotIndex) {
  return state.matchData.slots[slotIndex];
}

// "Q2b" etc. `period` is the bare "Q2"; `h` is the slot's letter within the period
// (a–d), empty when a period is a single slot.
function periodLabel(slotIndex, md = state.matchData) {
  const label = md.match.period_label || "Quarter";
  const short = label === "Half" ? "H" : "Q";
  const spp = slotsPerPeriod(md);
  const p = Math.floor(slotIndex / spp) + 1;
  const h = spp > 1 ? "abcd"[slotIndex % spp] : "";
  return { p, h, label: `${short}${p}${h}`, period: `${short}${p}`, periodLabel: label };
}

// Plain-language "when" for a slot within its period: "start", then "mid" (2 slots
// per period, as always) or the minute mark ("+10′") when a period has 3–4 slots.
// Empty when a period is one slot.
function slotSubLabel(slotIndex, md = state.matchData) {
  const spp = slotsPerPeriod(md);
  const k = slotIndex % spp;
  if (spp === 1) return "";
  if (k === 0) return "start";
  if (spp === 2) return "mid";
  const mins = (md.match.quarter_length_mins || 0) / spp * k;
  return mins ? `+${Math.round(mins * 10) / 10}′` : `sub ${k}`;
}

// Columns per stacked plan table: whole periods, at most 4 slots across
// (2 periods of 2, 4 of 1, 1 of 3 or 4). Shared with plan-image.js.
export function planChunk(md = state.matchData) {
  const spp = slotsPerPeriod(md);
  return Math.max(1, Math.floor(4 / spp)) * spp;
}

// "12 slots total · 10 min each" for a non-default split, else "" (default plans
// look exactly as they always have).
export function planSlotsReadout(md = state.matchData) {
  const spp = slotsPerPeriod(md);
  if (spp === 2 || !md.match.quarter_length_mins) return "";
  return slotsReadout(md.match.quarters || Math.ceil(md.slots.length / spp),
    md.match.quarter_length_mins, spp);
}

function slotPlayerNames(slot) {
  return new Set(Object.values(slot.lineup).map(p => p.name));
}

function incomingSubs(cur, nxt) {
  if (!nxt) return new Set();
  const curNames = slotPlayerNames(cur);
  return new Set(Object.values(nxt.lineup).map(p => p.name).filter(n => !curNames.has(n)));
}

function outgoingSubs(cur, nxt) {
  if (!nxt) return new Set();
  const nxtNames = slotPlayerNames(nxt);
  return new Set(Object.values(cur.lineup).map(p => p.name).filter(n => !nxtNames.has(n)));
}

// The period (quarter/half) index a slot belongs to (slotsPerPeriod slots each).
function periodOf(slotIndex) { return Math.floor(slotIndex / slotsPerPeriod()); }
// The period actually in play (tied to the running clock), independent of what's viewed.
function livePeriod() { return periodOf(state.liveSlot || 0); }

// Whether a goal can be recorded on the currently-viewed slot. In a live match the
// coach can freely browse past/future slots, but goals only belong to the live
// period; a completed match is edit-on-confirm (see confirmGoalEdit).
function canRecordGoalHere() {
  if (!can("run_matchday")) return false;  // assistants view the match read-only (T3.2)
  if (state.editMode || !state.matchStarted) return false;
  if (state.matchData?.match?.status === "completed") return true;
  return periodOf(state.currentSlot) === livePeriod();
}

// A finished match's report is read-only until the coach explicitly opts in.
// Guards both goal-edit paths (long-press to add, tap badge to remove) so goals
// can't be silently changed on a completed match — and, combined with restoring
// goalCounts on open, so an accidental tap can't overwrite the real tally.
function confirmGoalEdit() {
  if (!can("run_matchday")) return false;
  if (state.matchData?.match?.status !== "completed") return true;
  if (state.reportEditUnlocked) return true;
  if (confirm("This match is finished. Edit the match report?")) {
    state.reportEditUnlocked = true;
    return true;
  }
  return false;
}

// Goal celebration — a few firework bursts of confetti. Purely decorative:
// pointer-events:none so it never blocks recording, self-removes, and is skipped
// entirely under prefers-reduced-motion.
function celebrateGoal() {
  if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const layer = document.createElement("div");
  layer.className = "celebrate-layer";
  const colors = ["#A4CC46", "#F5B544", "#ffd700", "#3E8E97", "#E8D97A", "#ffffff"];
  for (let b = 0; b < 3; b++) {                    // 3 staggered firework bursts
    const cx = 20 + Math.random() * 60;            // vw
    const cy = 18 + Math.random() * 32;            // vh
    for (let i = 0; i < 24; i++) {
      const p = document.createElement("div");
      p.className = "celebrate-particle";
      const angle = (Math.PI * 2 * i) / 24 + Math.random() * 0.3;
      const dist = 80 + Math.random() * 120;       // px from the burst origin
      p.style.left = cx + "vw";
      p.style.top = cy + "vh";
      p.style.background = colors[Math.floor(Math.random() * colors.length)];
      p.style.setProperty("--dx", Math.cos(angle) * dist + "px");
      p.style.setProperty("--dy", Math.sin(angle) * dist + "px");
      p.style.animationDelay = (b * 0.15) + "s";
      layer.appendChild(p);
    }
  }
  document.body.appendChild(layer);
  setTimeout(() => layer.remove(), 1700);
}

// ── Pitch rendering ───────────────────────────────────────────────────────────
function playerCircle(name, role, isIncoming, isOutgoing, isGk = false, onSwapClick = null, dragData = null) {
  const div = document.createElement("div");
  div.className = "player-circle tappable";
  if (isIncoming) div.classList.add("incoming");
  if (isGk) div.classList.add("is-gk");

  const goals = state.goalCounts[name] || 0;
  const shirtNum = state.shirtNumbers[name];
  const avatarContent = shirtNum != null ? String(shirtNum) : abbrevName(name);
  const avatarConflict = shirtNum != null && isShirtConflict(name) ? " number-conflict" : "";
  div.innerHTML = `
    <div class="circle-avatar${avatarConflict}">${avatarContent}</div>
    <div class="circle-name">${name}</div>
    <div class="circle-role">${role}</div>
  `;

  const avatar = div.querySelector(".circle-avatar");

  if (isGk) {
    const gloves = document.createElement("span");
    gloves.className = "gk-gloves";
    gloves.textContent = "🧤";
    avatar.appendChild(gloves);
  }

  if (isIncoming) {
    const badge = document.createElement("div");
    badge.className = "sub-badge sub-in";
    badge.textContent = "↑";
    avatar.appendChild(badge);
  } else if (isOutgoing) {
    const badge = document.createElement("div");
    badge.className = "sub-badge sub-out";
    badge.textContent = "↓";
    avatar.appendChild(badge);
  }

  if (goals > 0) {
    const goalBadge = document.createElement("div");
    goalBadge.className = "goal-badge";
    goalBadge.textContent = `⚽ ${goals}`;
    goalBadge.addEventListener("click", e => {
      e.stopPropagation();
      if (!canRecordGoalHere() || !confirmGoalEdit()) return;
      state.goalCounts[name] = Math.max(0, (state.goalCounts[name] || 0) - 1);
      queueLiveGoalSave();
      render();
    });
    avatar.appendChild(goalBadge);
  }

  let pressTimer = null;
  let dragMoved = false;  // set true by a pointer-drag so the trailing click doesn't open the picker
  div.addEventListener("pointerdown", () => {
    if (!canRecordGoalHere()) return; // no goals while adjusting, reviewing, or browsing a non-live period
    pressTimer = setTimeout(() => {
      pressTimer = null;
      if (!confirmGoalEdit()) return;
      state.goalCounts[name] = (state.goalCounts[name] || 0) + 1;
      queueLiveGoalSave();
      div.classList.add("goal-scored");
      setTimeout(() => div.classList.remove("goal-scored"), 600);
      if (navigator.vibrate) navigator.vibrate(80);
      celebrateGoal();
      render();
    }, 600);
  });
  div.addEventListener("pointerup",    () => clearTimeout(pressTimer));
  div.addEventListener("pointerleave", () => clearTimeout(pressTimer));

  if (onSwapClick) {
    div.addEventListener("click", (e) => {
      // A pointer-drag that actually moved handles its own swap — don't also open the picker.
      if (dragMoved) { dragMoved = false; return; }
      // In edit mode there's no pressTimer (goal recording disabled), so always fire.
      // In live mode only fire on short tap, not after a long-press goal.
      if (state.editMode || pressTimer !== null) {
        onSwapClick();
      }
    });
  }

  // Same-slot position swap via a Pointer-Events drag (works for mouse, touch and
  // pen — unlike the old HTML5 Drag-and-Drop API, which never fired on touch).
  if (dragData) {
    div.classList.add("draggable-coin");        // CSS gives this touch-action: none
    div.dataset.slotIndex = dragData.slotIndex;  // identity in the DOM so elementFromPoint can resolve a target
    div.dataset.posKey = dragData.posKey;

    let dragging = false;
    let startX = 0, startY = 0;
    const THRESHOLD = 6;  // px of travel before a press counts as a drag rather than a tap

    const coinUnder = (x, y) => {
      const el = document.elementFromPoint(x, y);
      const coin = el && el.closest(".draggable-coin");
      return coin && coin !== div && Number(coin.dataset.slotIndex) === dragData.slotIndex ? coin : null;
    };
    const clearHover = () =>
      document.querySelectorAll(".draggable-coin.drag-over").forEach(c => c.classList.remove("drag-over"));

    div.addEventListener("pointerdown", e => {
      if (!state.editMode || (e.button != null && e.button > 0)) return;
      dragging = true;
      dragMoved = false;
      startX = e.clientX;
      startY = e.clientY;
      state.dragState = { slotIndex: dragData.slotIndex, posKey: dragData.posKey, playerName: name };
      try { div.setPointerCapture(e.pointerId); } catch { /* older browsers */ }
    });

    div.addEventListener("pointermove", e => {
      if (!dragging) return;
      if (!dragMoved && Math.hypot(e.clientX - startX, e.clientY - startY) < THRESHOLD) return;
      dragMoved = true;
      div.classList.add("dragging");
      clearHover();
      coinUnder(e.clientX, e.clientY)?.classList.add("drag-over");
    });

    const endDrag = e => {
      if (!dragging) return;
      dragging = false;
      div.classList.remove("dragging");
      try { div.releasePointerCapture(e.pointerId); } catch { /* no-op */ }
      const target = dragMoved ? coinUnder(e.clientX, e.clientY) : null;
      clearHover();
      state.dragState = null;
      if (!target) return;
      // Swap the two players within the slot (local edit; locks the slot for recalculation).
      const slot = state.matchData.slots[dragData.slotIndex];
      const targetPos = target.dataset.posKey;
      const a = slot.lineup[dragData.posKey];
      slot.lineup[dragData.posKey] = slot.lineup[targetPos];
      slot.lineup[targetPos] = a;
      state.lockedSlots.add(dragData.slotIndex);
      render();
    };
    div.addEventListener("pointerup", endDrag);
    div.addEventListener("pointercancel", endDrag);
  }

  return div;
}

function render() {
  const slot = slotObj(state.currentSlot);
  const nextSlot = state.matchData.slots[state.currentSlot + 1] || null;
  const { label } = periodLabel(state.currentSlot);
  const formation = state.matchData.match.formation || "1-2-1";
  const teamSize = state.matchData.match.team_size || 5;

  // Only show sub arrows when the next slot is a mid-period sub point
  const isMidPeriod = nextSlot && !isPeriodStart(state.currentSlot + 1);
  const incoming = isMidPeriod ? incomingSubs(slot, nextSlot) : new Set();
  const outgoing = isMidPeriod ? outgoingSubs(slot, nextSlot) : new Set();

  const match = state.matchData.match;
  const date = new Date(match.date + "T12:00:00");
  const dateStr = date.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });

  document.getElementById("match-title").textContent =
    `${dateStr}  ·  vs ${match.opponent || "Unknown"}`;
  document.getElementById("slot-label").textContent = label;
  document.getElementById("slot-counter").textContent =
    `Slot ${state.currentSlot + 1} of ${state.matchData.slots.length}`;

  const skillEl = document.getElementById("slot-skill");
  const skillTotal = slot.skill_total || 0;
  if (skillTotal > 0) {
    skillEl.textContent = `⚡ ${skillTotal}`;
    skillEl.hidden = false;
  } else {
    skillEl.hidden = true;
  }

  const dots = document.querySelectorAll(".progress-dot");
  const totalSlotDots = state.matchData.slots.length;
  const showLive = state.matchStarted && state.matchData.match.status !== "completed";
  const liveP = livePeriod();
  dots.forEach((dot, i) => {
    const isFinalDot = i === totalSlotDots;
    dot.classList.toggle("active", !isFinalDot && i === state.currentSlot);
    dot.classList.toggle("done", !isFinalDot && i < state.currentSlot);
    // Ring the dots of the period actually in play, so "where's live" is always visible.
    dot.classList.toggle("live", showLive && !isFinalDot && periodOf(i) === liveP);
    if (isFinalDot) { dot.classList.remove("active", "done", "live"); }
  });

  // Build replacement map for bench display
  const replacementMap = new Map();
  if (nextSlot && isMidPeriod) {
    const unpairedOut = new Set(outgoing);
    const allPos = ["GK", ...formationPositions(formation)];
    allPos.forEach(pos => {
      const cur = slot.lineup[pos]?.name;
      const nxt = nextSlot.lineup[pos]?.name;
      if (nxt && cur && incoming.has(nxt) && outgoing.has(cur)) {
        replacementMap.set(nxt, cur);
        unpairedOut.delete(cur);
      }
    });
    const leftoverOut = [...unpairedOut];
    let li = 0;
    incoming.forEach(inName => {
      if (!replacementMap.has(inName) && leftoverOut[li]) {
        replacementMap.set(inName, leftoverOut[li++]);
      }
    });
  }

  // Dynamic pitch rendering based on formation
  const pitch = document.getElementById("pitch");
  pitch.innerHTML = "";
  pitch.className = teamSize >= 9 ? "pitch pitch-large" : "pitch";
  if (state.editMode) pitch.classList.add("edit-mode");

  // Whiteboard mode — paper look when adjusting plan
  const pitchWrapper = document.querySelector(".pitch-wrapper");
  const benchSection = document.querySelector(".bench-section");
  pitchWrapper?.classList.toggle("whiteboard", state.editMode);
  benchSection?.classList.toggle("whiteboard", state.editMode);
  document.getElementById("edit-mode-badge").classList.toggle("visible", state.editMode);

  const { defense, midfield, forward } = parseFormation(formation);

  // Build rows: FWD, MID, DEF, GK (top to bottom on screen)
  const rows = [
    { keys: FWD_KEYS[forward] || [] },
    { keys: MID_KEYS[midfield] || [] },
    { keys: DEF_KEYS[defense] || [] },
    { keys: ["GK"] },
  ];

  rows.forEach(row => {
    const rowEl = document.createElement("div");
    rowEl.className = "pitch-row";
    if (row.keys.length > 1) rowEl.classList.add("multi-row");

    row.keys.forEach(posKey => {
      const player = slot.lineup[posKey];
      const name = player?.name ?? "";
      const isEmpty = !name;
      const isGk = posKey === "GK";
      // Tinkering: tap opens the swap picker. Live: a short tap on a player opens
      // Goal / Remove (injured) — the long-press goal still works.
      const liveTap = !state.editMode && !isEmpty && player?.id != null
        && state.matchData.match.status === "in_progress" && canRecordGoalHere();
      const swapHandler = state.editMode ? () => openSwapPicker(pitchSwapCtx(), state.currentSlot, posKey, name)
        : liveTap ? () => openPlayerActionMenu(player, { posKey }) : null;
      const dragData = state.editMode && !isEmpty ? { slotIndex: state.currentSlot, posKey } : null;
      const circle = playerCircle(name || posKey, displayPos(posKey), incoming.has(name), outgoing.has(name), isGk, swapHandler, dragData);
      if (isEmpty) circle.classList.add("empty-slot");
      rowEl.appendChild(circle);
    });

    pitch.appendChild(rowEl);
  });

  // Build set of removed player IDs for quick lookup
  const removedIds = new Set(Object.keys(state.removedPlayers).map(Number));

  // Bench
  const bench = document.getElementById("bench-list");
  bench.innerHTML = "";
  slot.bench.forEach(p => {
    const isRemoved = removedIds.has(p.id);
    const li = document.createElement("li");
    li.className = "bench-player";
    if (incoming.has(p.name)) li.classList.add("incoming");
    if (isRemoved) li.classList.add("bench-removed");

    const shirtNum = state.shirtNumbers[p.name];
    const avatarContent = shirtNum != null ? String(shirtNum) : p.name.slice(0, 3).toUpperCase();
    const replacing = replacementMap.get(p.name);
    const subLabel = replacing ? `<span class="bench-arrow">↑ On for ${replacing}</span>` : "";
    const removedLabel = isRemoved ? `<span class="bench-removed-badge">Removed</span>` : "";

    li.innerHTML = `
      <span class="bench-avatar">${avatarContent}</span>
      <span class="bench-name">${p.name}</span>
      ${subLabel}${removedLabel}
    `;

    if (state.matchStarted) {
      if (isRemoved) {
        li.addEventListener("click", () => openReinstateOverlay(p));
      } else {
        li.addEventListener("click", () => openPlayerActionMenu(p, { bench: true }));
      }
    }

    bench.appendChild(li);
  });

  // Buttons
  const btnPrev = document.getElementById("btn-prev");
  const btnNext = document.getElementById("btn-next");
  const btnAdjust = document.getElementById("btn-adjust");
  const startMatchBar = document.getElementById("start-match-bar");
  const liveBadge = document.getElementById("live-badge");

  const endMatchBar = document.getElementById("end-match-bar");
  const isCompleted = state.matchData.match.status === "completed";
  const isLastSlot = state.currentSlot === state.matchData.slots.length - 1;
  // One LIVE marker: the "● LIVE" next to the period name (it also tells you
  // which period is live while browsing). The header and on-pitch copies are gone.

  // Manual assign bar: visible in review mode when not already in manual/edit mode
  const manualAssignBar = document.getElementById("manual-assign-bar");
  if (manualAssignBar) {
    manualAssignBar.hidden = state.matchStarted || state.editMode || state.manualRotationMode || state.showingReport;
  }

  // "◀ Plan" pill: back to the review grid, only while browsing an unstarted
  // plan on the pitch (hidden during tinkering and once the match is live).
  document.getElementById("btn-review-plan").hidden = state.matchStarted || state.editMode;

  // "◀ Full Time" pill: on a finished match the coach browses the slots on the
  // pitch; this returns them to the shareable Full Time card.
  document.getElementById("btn-fulltime-pill").hidden = !isCompleted;

  if (!state.matchStarted) {
    // Review mode: coach browses the plan before starting
    startMatchBar.hidden = state.editMode;
    endMatchBar.hidden = true;
    liveBadge.hidden = true;
    btnPrev.disabled = state.currentSlot === 0 || state.editMode;
    btnNext.disabled = state.editMode;
    btnNext.textContent = (isLastSlot && !state.editMode) ? "Summary ▶" : "Next ▶";
    btnAdjust.hidden = false;
    btnAdjust.textContent = state.editMode ? "Done" : "Tinker";
    document.getElementById("btn-jump-live").hidden = true;
  } else {
    // Live mode (in_progress or completed)
    startMatchBar.hidden = true;
    // "End early" bar shows on live, non-final slots. On the final slot the Next
    // button itself becomes "End Match", so hide the bar there to avoid two
    // buttons both labelled "End Match".
    endMatchBar.hidden = isCompleted || isLastSlot;
    liveBadge.hidden = true;
    // "Return to plan review" only while the match hasn't progressed past period 1
    document.getElementById("btn-return-plan").hidden = state.liveSlot !== 0 || isCompleted;
    btnPrev.disabled = state.currentSlot === 0 || state.editMode;
    btnNext.disabled = state.editMode || (isCompleted && isLastSlot);
    btnNext.textContent = !isLastSlot ? "Next ▶" : (can("run_matchday") ? "End Match" : "Summary ▶");

    // Already-played periods are frozen (can't rewrite history); the live period and
    // any future period the coach is previewing stay tinkerable.
    const isPlayedPeriod = periodOf(state.currentSlot) < livePeriod();
    if (isPlayedPeriod || isCompleted) {
      btnAdjust.hidden = true;
    } else {
      btnAdjust.hidden = false;
      btnAdjust.textContent = state.editMode ? "Done" : "Tinker";
    }
    // Offer a jump back to the live period whenever the coach has browsed away.
    const viewingLive = periodOf(state.currentSlot) === livePeriod();
    document.getElementById("btn-jump-live").hidden = isCompleted || viewingLive;
  }

  // When the End Match bar is visible it becomes the bottom-most element, so it
  // (not .controls) carries the safe-area inset — flag the screen for the CSS.
  document.getElementById("screen-pitch").classList.toggle("has-end-bar", !endMatchBar.hidden);

  // "Recalculate rest of match": only while tinkering a plan (not manual-assign,
  // not on the final slot — nothing follows it).
  document.getElementById("btn-recalc-following").hidden =
    !state.editMode || state.manualRotationMode || isLastSlot;
  // "Player unavailable" (late withdrawal): while tinkering a plan before kick-off.
  document.getElementById("withdraw-bar-pitch").hidden =
    !state.editMode || state.manualRotationMode || state.matchStarted;

  // Live "Own goal (opposition)" quick-record — same gate as per-player goals
  // (match started, viewing the live period or a finished match being edited).
  document.getElementById("btn-record-og").hidden = !canRecordGoalHere();

  // Slot-label badges: LIVE (this is the period in play) and LOCKED (coach-edited).
  const slotLabelEl = document.getElementById("slot-label");
  if (state.matchStarted && !isCompleted && periodOf(state.currentSlot) === livePeriod()) {
    slotLabelEl.innerHTML += ' <span class="slot-live-badge">● LIVE</span>';
  }
  if (state.lockedSlots.has(state.currentSlot)) {
    slotLabelEl.innerHTML += ' <span class="slot-locked-badge">LOCKED</span>';
  }

  // "Start next period?" prompt: shown when the coach has browsed to the first slot
  // of the period right after the live one. Starting it advances the live period and
  // resets the clock; "Just browsing" leaves the match where it is. This is the only
  // way the match progresses — plain Next/Prev just move the view.
  const hint = document.getElementById("new-period-hint");
  const viewedPeriod = periodOf(state.currentSlot);
  const atNextLivePeriodStart = state.matchStarted && !isCompleted && !state.showingReport
    && !state.manualRotationMode
    && isPeriodStart(state.currentSlot)
    && viewedPeriod === livePeriod() + 1;
  if (atNextLivePeriodStart && state.newPeriodHintSlot !== state.currentSlot) {
    const label = state.matchData.match.period_label || "Quarter";
    document.getElementById("new-period-hint-text").textContent =
      `Start ${label} ${viewedPeriod + 1}, or just browsing ahead?`;
    document.getElementById("btn-new-period-reset").textContent = `Start ${label.toLowerCase()}`;
    hint.hidden = false;
  } else {
    hint.hidden = true;
  }
}

// ── Report ────────────────────────────────────────────────────────────────────
function renderReport() {
  document.getElementById("btn-jump-live").hidden = true;
  document.getElementById("btn-review-plan").hidden = true;
  document.getElementById("btn-fulltime-pill").hidden = true;

  const match = state.matchData.match;
  const date = new Date(match.date + "T12:00:00");
  const dateStr = date.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });

  document.getElementById("slot-label").textContent = state.matchStarted ? "Full Time" : "Summary";
  document.getElementById("slot-counter").textContent = state.matchStarted ? "Match report" : "All slots";
  document.getElementById("slot-skill").hidden = true;
  document.getElementById("match-title").textContent = `${dateStr}  ·  vs ${match.opponent || "Unknown"}`;

  document.querySelector(".pitch-wrapper").style.display = "none";
  document.querySelector(".bench-section").style.display = "none";
  document.getElementById("report-section").style.display = "block";

  // Keep progress dots visible — activate the Final dot
  document.getElementById("progress-dots").style.display = "";
  const allDots = document.querySelectorAll(".progress-dot");
  allDots.forEach((dot, i) => {
    const isFinalDot = dot.classList.contains("progress-dot-final");
    dot.classList.toggle("active", isFinalDot);
    dot.classList.toggle("done", !isFinalDot);
  });

  const list = document.getElementById("report-list");
  list.innerHTML = "";
  buildPlanGrid(list, state.matchData);

  document.getElementById("btn-prev").disabled = false;
  if (state.matchStarted && can("run_matchday")) {
    document.getElementById("btn-next").disabled = false;
    // The final-slot Next already reads "End Match" and brings the coach to this
    // summary; the confirm here finalises and opens Full Time.
    document.getElementById("btn-next").textContent = "Confirm ▶";
  } else {
    document.getElementById("btn-next").disabled = true;
    document.getElementById("btn-next").textContent = "Next ▶";
  }
  document.getElementById("btn-adjust").hidden = true;
  document.getElementById("btn-recalc-following").hidden = true;
  document.getElementById("withdraw-bar-pitch").hidden = true;
  document.getElementById("btn-record-og").hidden = true;
  // End Match bar: hidden on the report. The report's own "End Match" (btn-next)
  // is the primary end action here; the bar's button is the live-pitch "end early"
  // affordance and would otherwise show a second, redundant End Match button.
  const endBar = document.getElementById("end-match-bar");
  if (endBar) endBar.hidden = true;
  document.getElementById("start-match-bar").hidden = true;
  document.getElementById("manual-assign-bar").hidden = true;
}

function showMatch() {
  syncBackLabels();
  state.showingReport = false;
  state.showingChanges = false;
  document.querySelector(".pitch-wrapper").style.display = "";
  document.querySelector(".bench-section").style.display = "";
  document.getElementById("report-section").style.display = "none";
  document.getElementById("progress-dots").style.display = "";
  render();
}

// Load a match's plan into `state` (shared by the pitch view and the review
// screen). Returns the match status so callers can drive the timer/screen.
function loadMatchData(data) {
  state.matchData = data;
  // Read-only unless it's the caller's plan to change — and, for a LIVE match,
  // unless this is the device running it. Anyone else watches (polled, see
  // syncWatch) and, if they could run it, is offered Take control.
  const m = data.match || {};
  const live = m.status === "in_progress";
  state.controller = live ? (m.controller || null) : null;
  state.watching = live && (m.can_edit === false || (!!m.controller && !m.controller.is_me));
  setPlanEditable(m.can_edit !== false && !state.watching);
  state.showingReport = false;
  state.showingChanges = false;
  if (!state.manualRotationMode) state.editMode = false;
  state.manualRotationMode = data.manual_mode || false;
  state.lockedSlots = new Set(data.locked_slots || []);
  // Derived from the payload, never just reset: enterReviewView re-runs this with
  // the SAME in-memory object every time the coach taps "◀ Plan", so a plain
  // reset here would forget an edit made seconds ago. `tinkered` is the marker
  // applyAdjustResult leaves on that object; a match reopened from the API
  // instead carries its coach-locked slots back with it.
  state.planTinkered = !!data.tinkered || (data.locked_slots || []).length > 0;
  state.removedPlayers = data.removed_players || {};
  // Restore stored goals (empty for a planned match). Without this a reopened
  // match shows no scorers and a later save would wipe the real tally.
  Object.keys(state.goalCounts).forEach(k => delete state.goalCounts[k]);
  Object.assign(state.goalCounts, data.goals || {});
  // Opposition own goals (count for us, no named scorer) — restored per match.
  state.ownGoals = data.match?.own_goals || 0;
  state.reportEditUnlocked = false;
  // FA sub-U12 scoreline masking — persisted per match, drives the Full Time card
  // + share image (see showFulltime / buildResultBlob).
  state.hideScore = !!(data.match?.hide_score);

  // Determine match state
  const status = data.match?.status || "planned";
  state.matchStarted = status !== "planned";
  // liveSlot = the period in play (persisted as current_slot); currentSlot is the
  // viewed slot, which starts on the live one but is then free to browse. A
  // completed match has no live period, so browsing starts from the first slot
  // (not wherever current_slot was frozen at End Match) so Prev/Next always walk
  // the whole match reliably.
  state.liveSlot = data.match?.current_slot || 0;
  state.currentSlot = (state.matchStarted && status !== "completed") ? state.liveSlot : 0;
  return status;
}

function enterPitchView(data) {
  const status = loadMatchData(data);

  // Timer: a persistent count-up clock, running only while the match is live
  if (status === "in_progress") {
    adoptServerTimer(data);
    resumeMatchTimer();
  } else {
    stopTimerTicker();
  }
  updateControlBanner();
  syncWatch();

  showScreen("screen-pitch");
  document.querySelector(".pitch-wrapper").style.display = "";
  document.querySelector(".bench-section").style.display = "";
  document.getElementById("report-section").style.display = "none";

  // Generate progress dots dynamically (one per slot + a "Final" summary dot)
  const dotsContainer = document.getElementById("progress-dots");
  dotsContainer.innerHTML = "";
  dotsContainer.style.display = "";
  for (let i = 0; i < state.matchData.slots.length; i++) {
    const dot = document.createElement("div");
    dot.className = "progress-dot";
    dotsContainer.appendChild(dot);
  }
  const finalDot = document.createElement("div");
  finalDot.className = "progress-dot progress-dot-final";
  dotsContainer.appendChild(finalDot);

  render();
}

// ── "Review the plan" screen ──────────────────────────────────────────────────
// The landing after generating a plan (season + single tournament match): a
// per-player rotation grid, an under-slotted-player warning, and Tinker / Start /
// Back actions. Read-only — editing happens on the pitch ("Tinker") and persists
// via /adjust, then "◀ Plan" returns here with fresh counts.
// ── Whole-slot swap (Review the plan screen) ─────────────────────────────────────
// On the review grid the coach taps two quarter column-headers to swap their ENTIRE
// lineups (e.g. Q1a ⇄ Q2a). Reuses the adjust endpoint: both full lineups are sent
// as edits with ALL slots locked, so the engine applies the swap verbatim and
// regenerates nothing. Per-player totals are preserved (each player keeps the same
// number of appearances), so fairness is unaffected. The review screen is reached
// only for planned matches, so every slot is swappable.
let reviewSwapSel = null;  // slot_index selected as the first half of a pending swap
let reviewEditMode = false; // is the single-match review screen in Tinker mode?

function slotSwapLabel(slotIndex, md = state.matchData) {
  return `${periodLabel(slotIndex, md).period} ${slotSubLabel(slotIndex, md) || "start"}`;
}

// ── Swap edit context ────────────────────────────────────────────────────────
// Pitch tinkering, single-match review tinkering and tournament-card tinkering
// all route player/quarter swaps through openSwapPicker/executeSwap/performSlotSwap.
// The context says WHICH plan object the edit applies to and HOW to re-render it,
// so the same machinery can drive the pitch, the review screen, or one card among
// several on the tournament "all plans" page (where state.matchData isn't the card).
function pitchSwapCtx() {
  return {
    md: state.matchData,
    matchId: state.matchData.match.id,
    onEdited: (i) => { state.lockedSlots.add(i); state.planTinkered = true; },
    rerender: () => { render(); warnIfUnderSlotted(); },
  };
}

function reviewSwapCtx() {
  return {
    md: state.matchData,
    matchId: state.matchData.match.id,
    onEdited: (i) => { state.lockedSlots.add(i); state.planTinkered = true; },
    rerender: () => renderReview(),
  };
}

// Writes an adjustRotation result back into the context's plan and re-renders it.
function applySwapResult(ctx, result, slotIndex) {
  ctx.md.slots = result.slots;
  ctx.md.warnings = result.warnings;
  ctx.md.tinkered = true;
  if (slotIndex != null) ctx.onEdited?.(slotIndex);
  ctx.rerender();
}

// Whole-quarter swap: each slot takes on the OTHER slot's entire lineup; lock every
// slot so the engine applies the swap and rewrites nothing else.
async function performSlotSwap(ctx, aIdx, bIdx) {
  const slots = ctx.md.slots;
  const a = slots[aIdx], b = slots[bIdx];
  if (!a || !b) return;
  const toIdMap = lineup => Object.fromEntries(
    Object.entries(lineup).map(([pos, p]) => [pos, p.id]),
  );
  const edits = { [aIdx]: toIdMap(b.lineup), [bIdx]: toIdMap(a.lineup) };
  const locked = slots.map(s => s.slot_index);
  try {
    const result = await api.adjustRotation(ctx.matchId, edits, locked);
    ctx.md.slots = result.slots;
    ctx.md.warnings = result.warnings;
    ctx.md.tinkered = true;
    ctx.onEdited?.(aIdx);
    ctx.onEdited?.(bIdx);
    ctx.rerender();
    showToast(`Swapped ${slotSwapLabel(aIdx, ctx.md)} ⇄ ${slotSwapLabel(bIdx, ctx.md)}.`);
  } catch (err) {
    alert("Could not swap slots: " + err.message);
  }
}

// Tap a quarter header: first tap selects, second tap swaps (or deselects if same).
function onReviewSlotSelect(i) {
  if (reviewSwapSel === null) { reviewSwapSel = i; renderReview(); return; }
  if (reviewSwapSel === i) { reviewSwapSel = null; renderReview(); return; }
  const first = reviewSwapSel;
  reviewSwapSel = null;
  performSlotSwap(reviewSwapCtx(), first, i);
}

function enterReviewView(data) {
  loadMatchData(data);
  stopTimerTicker();
  state.reviewMode = "single";
  reviewSwapSel = null;  // clear any stale swap selection from a previous visit
  reviewEditMode = false;  // always open read-only; coach taps Tinker to edit
  showScreen("screen-review");
  renderReview();
  if (!state.matchStarted) maybeIntro("first-review");
}

// Landing for a reopened FINISHED match: the Full Time result card. loadMatchData
// restores the stored goals + hide_score flag; showFulltime renders the scoreline,
// scorers and share/export actions. "View on pitch" then browses the slots.
function enterFulltimeView(data) {
  loadMatchData(data);
  stopTimerTicker();
  showFulltime();
}

// Back buttons go to the tournament lobby for a tournament match, else the
// season match list — label them for where they actually go.
function syncBackLabels() {
  const toLobby = state.pitchBackContext === "tournament" && state.activeTournamentId;
  const label = toLobby ? "◀ Tournament" : "◀ Matches";
  document.getElementById("btn-pitch-back").textContent = label;
  document.getElementById("btn-review-back").textContent = label;
}

function renderReview() {
  syncBackLabels();
  const match = state.matchData.match;
  const date = new Date(match.date + "T12:00:00");
  const dateStr = date.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
  document.getElementById("review-title").textContent = `${dateStr} · vs ${match.opponent || "Unknown"}`;
  document.getElementById("review-actions-single").hidden = false;
  renderReviewMark("match", match.tournament_id ? null : match);

  // What the "Share" button turns into a PNG (see plan-image.js). Set here, not
  // read from `state.matchData` there, so the tournament "all plans" page can
  // hand over several matches through the same field.
  const venue = (match.home_away || "home") === "home" ? "Home" : "Away";
  setReviewShare({
    blocks: [{ md: state.matchData }],
    heading: state.teamInfo.team_name || "My Team",
    subheading: `${dateStr} · vs ${match.opponent || "Unknown"} · ${venue}`,
    filename: `team-sheet-${match.date}.png`,
    shareTitle: `Team sheet — vs ${match.opponent || "Unknown"}, ${dateStr}`,
  });

  // Tinkering is only offered on a planned (not started) plan the caller may edit.
  // When off, the grid is read-only; player-cell swaps and whole-quarter swaps both
  // live behind the toggle (the "TINKERING" pill shows while it's on).
  const canTinker = !state.matchStarted && can("edit_plan") && state.planEditable;
  if (!canTinker) reviewEditMode = false;
  const editable = reviewEditMode && canTinker;

  const tinkerBar = document.getElementById("review-tinker-bar");
  tinkerBar.hidden = !canTinker;
  document.getElementById("btn-review-tinker").textContent = editable ? "Done" : "✎ Tinker";
  document.getElementById("review-tinker-badge").classList.toggle("visible", editable);
  document.getElementById("btn-review-withdraw").hidden = !editable;
  document.getElementById("btn-review-addback").hidden = !editable;

  const grid = document.getElementById("review-grid");
  grid.classList.toggle("tinkering", editable);
  grid.innerHTML = "";
  const flags = planFlags(state.matchData);
  buildPositionGrid(grid, state.matchData, {
    markChanges: true,
    underSlotted: flags.names,
    onSlotSelect: editable ? onReviewSlotSelect : null,
    onCellSwap: editable ? (i, posKey, name) => openSwapPicker(reviewSwapCtx(), i, posKey, name) : null,
    selectedSlot: reviewSwapSel,
  });
  grid.appendChild(buildCountsStrip(state.matchData, flags.names));
  const skillToggle = document.createElement("button");
  skillToggle.type = "button";
  skillToggle.className = "btn-link plan-skill-toggle";
  skillToggle.textContent = state.showSkillRow ? "Hide skill balance" : "Show skill balance";
  skillToggle.addEventListener("click", () => {
    state.showSkillRow = !state.showSkillRow;
    renderReview();
  });
  grid.appendChild(skillToggle);

  const hint = document.getElementById("review-swap-hint");
  if (editable) {
    hint.textContent = reviewSwapSel === null
      ? "Tap a player to swap them, or tap two quarter headers to swap whole line-ups."
      : `Swapping ${slotSwapLabel(reviewSwapSel)} — tap another quarter to swap, or tap it again to cancel.`;
    hint.classList.toggle("review-swap-hint-active", reviewSwapSel !== null);
    hint.hidden = false;
  } else {
    hint.hidden = true;
  }

  // Coach-edited slots are the signal that this plan has been tinkered with —
  // a freshly generated one has none (manual-assign mode counts, the coach
  // placed every player there themselves).
  const tinkered = state.planTinkered
    || state.lockedSlots.size > 0
    || !!state.manualRotationMode;
  renderPlanFlags(document.getElementById("review-warning"), flags, { tinkered });
}

// Hands the current review screen's plan(s) to the Share button. Both flows call
// this while rendering; plan-image.js only ever reads `state.reviewShare`.
function setReviewShare(payload) {
  state.reviewShare = payload;
  document.getElementById("btn-review-share").hidden = !payload?.blocks?.length;
}

// Builds one match's review card (header + optional warning + grid + counts +
// Open button) for the combined tournament review page. Each card tinkers its own
// plan in place: its own Tinker toggle and its own quarter-swap selection, so one
// card's edits never touch another's — the single global state.matchData isn't this
// match. Per-card edits ride on md.tinkered, not the pitch's state.lockedSlots.
function buildReviewCard(md, { title, onOpen }) {
  const card = document.createElement("div");
  card.className = "review-card";
  const canTinker = md.match.can_edit !== false && can("edit_plan");
  let editing = false;
  let swapSel = null;

  card.innerHTML = `
    <div class="review-card-head">
      <span class="review-card-title">${title}</span>
      <div class="review-card-actions">
        ${canTinker ? `<button class="btn btn-sm btn-adjust review-tinker-btn" type="button">✎ Tinker</button>` : ""}
        ${canTinker ? `<button class="btn btn-withdraw btn-sm review-withdraw-btn" type="button" hidden>Player unavailable</button>
          <button class="btn btn-withdraw btn-sm review-addback-btn" type="button" hidden>Add a player</button>` : ""}
        <button class="btn btn-sm btn-secondary review-open-btn" type="button">Open ▶</button>
      </div>
    </div>
    <div class="review-warning review-warning-card" hidden></div>
    <div class="review-swap-hint review-card-hint" hidden></div>
    <div class="review-card-grid"></div>
    <div class="review-card-counts"></div>
  `;

  const gridEl = card.querySelector(".review-card-grid");
  const countsEl = card.querySelector(".review-card-counts");
  const hintEl = card.querySelector(".review-card-hint");
  const warnEl = card.querySelector(".review-warning");

  const ctx = {
    md,
    matchId: md.match.id,
    onEdited: () => {},  // card tinkering rides on md.tinkered, no global locked set
    rerender: () => paint(),
  };

  function onCardSlotSelect(i) {
    if (swapSel === null) { swapSel = i; paint(); return; }
    if (swapSel === i) { swapSel = null; paint(); return; }
    const first = swapSel;
    swapSel = null;
    performSlotSwap(ctx, first, i);
  }

  function paint() {
    const flags = planFlags(md);
    renderPlanFlags(warnEl, flags, { compact: true });
    gridEl.classList.toggle("tinkering", editing);
    gridEl.innerHTML = "";
    buildPositionGrid(gridEl, md, {
      markChanges: true,
      underSlotted: flags.names,
      onSlotSelect: editing ? onCardSlotSelect : null,
      onCellSwap: editing ? (i, posKey, name) => openSwapPicker(ctx, i, posKey, name) : null,
      selectedSlot: swapSel,
    });
    countsEl.innerHTML = "";
    countsEl.appendChild(buildCountsStrip(md, flags.names));
    if (editing) {
      hintEl.textContent = swapSel === null
        ? "Tap a player to swap them, or tap two quarter headers to swap whole line-ups."
        : `Swapping ${slotSwapLabel(swapSel, md)} — tap another quarter to swap, or tap it again to cancel.`;
      hintEl.classList.toggle("review-swap-hint-active", swapSel !== null);
      hintEl.hidden = false;
    } else {
      hintEl.hidden = true;
    }
    const tbtn = card.querySelector(".review-tinker-btn");
    if (tbtn) tbtn.textContent = editing ? "Done" : "✎ Tinker";
    const planned = (md.match.status || "planned") === "planned";
    card.querySelectorAll(".review-withdraw-btn, .review-addback-btn")
      .forEach(b => { b.hidden = !editing || !planned; });
  }

  if (canTinker) {
    card.querySelector(".review-tinker-btn").addEventListener("click", () => {
      editing = !editing;
      swapSel = null;
      paint();
      if (!editing) showToast("Sorted. Plan updated.");
    });
  }
  card.querySelector(".review-withdraw-btn")?.addEventListener("click", () => openWithdrawPicker(ctx, "out"));
  card.querySelector(".review-addback-btn")?.addEventListener("click", () => openWithdrawPicker(ctx, "in"));
  card.querySelector(".review-open-btn").addEventListener("click", onOpen);
  paint();
  return card;
}

// Wraps enterPitchView for the two "assign positions manually" entry points
// (new-match screen's "or assign positions manually" and the in-pitch-view
// "Manual assign" bar) — both used to set these two flags inline themselves.
function enterManualAssignMode(data) {
  if (!can("edit_plan")) { enterPitchView(data); return; }
  state.manualRotationMode = true;
  state.editMode = true;
  enterPitchView(data);
}

async function openMatch(matchId, backContext = "season") {
  // Route the pitch "back" button explicitly per entry path rather than via a
  // sticky global: season matches reset to "season", tournament matches pass
  // "tournament". Fixes the latent bug where opening any tournament match left
  // pitchBackContext stuck on "tournament" for every later season match.
  state.pitchBackContext = backContext;

  // Ensure shirt numbers are current
  refreshShirtNumbers();

  let data = await api.getMatch(matchId).catch(err => { alert(err.message); return null; });
  if (!data) return;

  if ((!data.slots || data.slots.length === 0) && data.match?.can_edit === false) {
    // Not this coach's match to generate — nothing to show until its owner does.
    showToast("There's no plan for this match yet.");
    return;
  }
  if (!data.slots || data.slots.length === 0) {
    data = await api.generateRotation(matchId).catch(err => {
      alert("Could not generate rotation: " + err.message);
      return null;
    });
    if (!data) return;
  }

  // A not-yet-started plan lands on the review screen; an in-progress match goes
  // to the live pitch; a finished match lands on its Full Time result card (the
  // shareable summary — coaches reopen finished matches mainly to share the
  // result), with "View on pitch" to browse the slots.
  const status = data.match?.status || "planned";
  if (status === "planned") {
    enterReviewView(data);
  } else if (status === "completed") {
    enterFulltimeView(data);
  } else {
    enterPitchView(data);
  }
}

// Manual assign from within pitch view (works for both season and tournament matches)
document.getElementById("btn-manual-slots-pitch").addEventListener("click", async () => {
  const btn = document.getElementById("btn-manual-slots-pitch");
  btn.disabled = true;
  btn.textContent = "Setting up…";
  try {
    const data = await api.blankRotation(state.matchData.match.id);
    enterManualAssignMode(data);
  } catch (err) {
    alert("Error: " + err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "or assign positions manually";
  }
});

// ── Review-screen controls ────────────────────────────────────────────────────
// View on pitch: open the pitch on the current (unstarted) plan in BROWSE mode
// (edit off) so Prev/Next flick through the slots. The pitch's own "Tinker"
// button toggles editing (persists via /adjust); "◀ Plan" returns here.
document.getElementById("btn-review-view").addEventListener("click", () => {
  enterPitchView(state.matchData);
});

// Tinker toggle on the single-match review screen — makes player cells and quarter
// headers tappable; exiting toasts, like the pitch's own Tinker button.
document.getElementById("btn-review-tinker").addEventListener("click", () => {
  if (!can("edit_plan")) return;
  const finishing = reviewEditMode;
  reviewEditMode = !reviewEditMode;
  reviewSwapSel = null;
  renderReview();
  if (finishing) showToast("Sorted. Plan updated.");
});

document.getElementById("btn-review-start").addEventListener("click", () => {
  enterPitchView(state.matchData);
  doStartMatch();
});

document.getElementById("btn-review-back").addEventListener("click", () => {
  if (state.reviewMode === "tournament-all" ||
      (state.pitchBackContext === "tournament" && state.activeTournamentId)) {
    loadTournamentLobby(state.activeTournamentId);
  } else {
    loadHome();
  }
});

// "◀ Plan" pill on the pitch — jump back to the review grid (pre-start only).
document.getElementById("btn-review-plan").addEventListener("click", () => {
  enterReviewView(state.matchData);
});

// "◀ Full Time" pill on the pitch — back to the finished match's result card.
document.getElementById("btn-fulltime-pill").addEventListener("click", () => {
  showFulltime();
});

// ── Pitch controls ────────────────────────────────────────────────────────────
document.getElementById("btn-start-match-cta").addEventListener("click", () => doStartMatch());

document.getElementById("btn-next").addEventListener("click", async () => {
  if (state.showingReport) {
    if (state.matchStarted) doEndMatch();
    return;
  }
  if (state.currentSlot < state.matchData.slots.length - 1) {
    const prevSlotObj = state.matchData.slots[state.currentSlot];
    state.currentSlot++;
    // Next only MOVES THE VIEW in a live match — the match progresses via the
    // "Start period" prompt, so browsing ahead never commits or locks anything.
    // Let the prompt re-appear when landing on the next-period boundary again.
    state.newPeriodHintSlot = null;
    // Except when the live period's time is up: then Next from the live period
    // simply starts the next one (no "Start quarter / Browse only" prompt).
    if (periodTimeUp(prevSlotObj) && isPeriodStart(state.currentSlot)
        && periodOf(state.currentSlot) === livePeriod() + 1) {
      startViewedPeriod();
      const label = state.matchData.match.period_label || "Quarter";
      showToast(`${label} ${periodOf(state.currentSlot) + 1} started`);
      return;
    }

    // Manual mode: carry prev slot's lineup into the next empty slot, then auto-tinker
    if (state.manualRotationMode) {
      const nextSlotObj = state.matchData.slots[state.currentSlot];
      const nextIsEmpty = Object.keys(nextSlotObj.lineup || {}).length === 0;
      const prevHasLineup = Object.keys(prevSlotObj.lineup || {}).length > 0;
      if (nextIsEmpty && prevHasLineup) {
        const edits = { [state.currentSlot]: {} };
        Object.entries(prevSlotObj.lineup).forEach(([pos, player]) => {
          if (player && player.id != null) edits[state.currentSlot][pos] = player.id;
        });
        const slotsToLock = state.matchData.slots.map(s => s.slot_index);
        const statusEl = document.getElementById("adjust-status");
        statusEl.hidden = false;
        try {
          const result = await api.adjustRotation(state.matchData.match.id, edits, slotsToLock);
          state.matchData.slots = result.slots;
          if (result.locked_slots) state.lockedSlots = new Set(result.locked_slots);
        } catch (_) { /* carry forward failed, slot stays empty */ }
        statusEl.hidden = true;
      }
      state.editMode = true; // always auto-tinker in manual mode when moving to next slot
      render();
      return;
    }

    render();
  } else {
    // Last slot — show match report
    state.showingReport = true;
    renderReport();
  }
});

document.getElementById("btn-prev").addEventListener("click", () => {
  if (state.showingReport) { showMatch(); return; }
  if (state.currentSlot > 0) {
    state.currentSlot--;
    state.newPeriodHintSlot = null;
    render();
  }
});

// Jump the view straight back to the live slot after browsing away.
document.getElementById("btn-jump-live").addEventListener("click", () => {
  state.currentSlot = state.liveSlot;
  state.newPeriodHintSlot = null;
  state.showingReport = false;
  state.showingChanges = false;
  showMatch();
});

// ── End match ─────────────────────────────────────────────────────────────────
document.getElementById("btn-end-match").addEventListener("click", () => {
  const lastPeriod = periodOf(state.matchData.slots.length - 1);
  // No confirmation only when the match has genuinely reached its final period;
  // browsing to the report early (live period still behind) still needs confirming.
  if (livePeriod() >= lastPeriod) {
    doEndMatch();
  } else {
    document.getElementById("end-match-overlay").hidden = false;
  }
});

document.getElementById("btn-end-cancel").addEventListener("click", () => {
  document.getElementById("end-match-overlay").hidden = true;
});

document.getElementById("btn-end-confirm").addEventListener("click", () => {
  document.getElementById("end-match-overlay").hidden = true;
  doEndMatch();
});

async function doEndMatch() {
  if (!can("run_matchday")) return;  // viewers (incl. a device that lost control) never end a match
  clearMatchTimer();
  // Save goals and mark match completed, then show Full Time screen
  if (state.matchData?.match.id) {
    const oppGoals = state.matchData.match.opponent_goals || 0;
    await withSaveToast(() => api.saveGoals(state.matchData.match.id, state.goalCounts, oppGoals, state.hideScore, state.ownGoals));
    await withSaveToast(() => api.updateProgress(state.matchData.match.id, state.currentSlot, "completed"));
    state.matchData.match.status = "completed";
  }
  await showFulltime();
}

// ── Match timer ───────────────────────────────────────────────────────────────
// A single count-up match clock, started when the coach taps Start Match. State
// lives in localStorage keyed by match id, so the clock reflects real elapsed
// time regardless of navigating between quarters, going back to the match list,
// or reloading the page — it never resets to 0:00 until the match ends.
function timerKey() {
  return state.matchData?.match?.id != null ? `gaffer_timer_${state.matchData.match.id}` : null;
}

function readTimer() {
  const key = timerKey();
  if (!key) return null;
  try {
    return JSON.parse(localStorage.getItem(key));
  } catch (_) {
    return null;
  }
}

function writeTimer(timerState) {
  const key = timerKey();
  if (key) localStorage.setItem(key, JSON.stringify(timerState));
}

// The clock also lives on the server (as "elapsed so far", never a wall-clock time,
// so two phones needn't agree on the time of day) — that is what a viewer, or a
// device taking over, shows. localStorage stays the running device's working copy:
// it keeps ticking through a dropped connection and is pushed again when back online.
let timerUnsynced = false;
function pushTimer() {
  const id = state.matchData?.match?.id;
  const timerState = readTimer();
  if (id == null || !timerState || state.watching || !can("run_matchday")) return;
  if (state.matchData.match.status !== "in_progress") return;
  api.setTimer(id, timerState.pausedAt == null, Math.round(timerElapsedSecs(timerState) * 1000))
    .then(() => { timerUnsynced = false; })
    .catch(() => { timerUnsynced = true; });
}
function retryTimerPush() { if (timerUnsynced && !document.hidden) pushTimer(); }
window.addEventListener("online", retryTimerPush);
document.addEventListener("visibilitychange", retryTimerPush);

// Take the server's clock — unless this is the device running the match and it has
// its own (it is the source of the server's copy, and may be ahead of it offline).
function adoptServerTimer(data, { force = false } = {}) {
  const t = data.match?.timer;
  if (!t) return;
  if (!force && !state.watching && readTimer()) return;
  const now = Date.now();
  writeTimer({ startedAt: now - t.elapsed_ms, pausedAt: t.running ? null : now, pausedAccumMs: 0 });
}

// Elapsed seconds, accounting for any paused intervals
function timerElapsedSecs(timerState) {
  if (!timerState) return 0;
  const end = timerState.pausedAt ?? Date.now();
  return Math.max(0, (end - timerState.startedAt - (timerState.pausedAccumMs || 0)) / 1000);
}

// The coach can hide the match clock per match via the create-match "show timer"
// toggle (show_timer === 0). Undefined/legacy plans default to shown.
function timerEnabled() {
  return state.matchData?.match?.show_timer !== 0;
}

// Called from Start Match — begins a fresh clock for this match
function beginMatchTimer() {
  if (!timerEnabled()) return;
  writeTimer({ startedAt: Date.now(), pausedAt: null, pausedAccumMs: 0 });
  startTimerTicker();
}

// Called on re-entering a live match — resume the existing clock (or start one
// if none is stored, e.g. it was cleared)
function resumeMatchTimer() {
  if (!timerEnabled()) return;
  if (!readTimer()) {
    if (state.watching) { stopTimerTicker(); return; }  // a viewer never invents a clock
    writeTimer({ startedAt: Date.now(), pausedAt: null, pausedAccumMs: 0 });
    pushTimer();
  }
  startTimerTicker();
}

// Reset the clock to 0:00 (running) — used from the reset button and the
// new-period prompt
function resetMatchTimer() {
  writeTimer({ startedAt: Date.now(), pausedAt: null, pausedAccumMs: 0 });
  pushTimer();
  updateTimerDisplay();
}

// Stop ticking + hide, but KEEP the stored clock so it persists across navigation
function stopTimerTicker() {
  clearInterval(state.timerInterval);
  state.timerInterval = null;
  document.getElementById("match-timer").hidden = true;
}

// End the clock for good (full time / return to plan)
function clearMatchTimer() {
  const key = timerKey();
  if (key) localStorage.removeItem(key);
  stopTimerTicker();
}

function startTimerTicker() {
  clearInterval(state.timerInterval);
  state.timerInterval = setInterval(updateTimerDisplay, 500);
  updateTimerDisplay();
}

function updateTimerDisplay() {
  const wrap = document.getElementById("match-timer");
  const timerState = readTimer();
  if (!timerEnabled() || !state.matchStarted || state.showingReport || !timerState) {
    wrap.hidden = true;
    return;
  }
  wrap.hidden = false;
  const total = Math.floor(timerElapsedSecs(timerState));
  const mm = String(Math.floor(total / 60)).padStart(2, "0");
  const ss = String(total % 60).padStart(2, "0");
  document.getElementById("timer-display").textContent = `${mm}:${ss}`;
  const paused = timerState.pausedAt != null;
  document.getElementById("btn-timer-pause").textContent = paused ? "▶" : "⏸";
  // Reset is only offered while paused — prevents accidental resets during play
  document.getElementById("btn-timer-reset").hidden = !paused;
}

document.getElementById("btn-timer-pause").addEventListener("click", () => {
  const timerState = readTimer();
  if (!timerState) return;
  if (timerState.pausedAt == null) {
    timerState.pausedAt = Date.now();
  } else {
    timerState.pausedAccumMs = (timerState.pausedAccumMs || 0) + (Date.now() - timerState.pausedAt);
    timerState.pausedAt = null;
  }
  writeTimer(timerState);
  pushTimer();
  updateTimerDisplay();
});

document.getElementById("btn-timer-reset").addEventListener("click", () => {
  if (readTimer() && confirm("Reset the match clock to 0:00?")) resetMatchTimer();
});

// True when the coach is moving on from the live period and its clock has run
// (near enough) its full length — so Next means "start the next period".
function periodTimeUp(fromSlot) {
  if (!state.matchStarted || !can("run_matchday") || state.manualRotationMode) return false;
  if (state.matchData.match.status !== "in_progress" || !timerEnabled()) return false;
  if (!fromSlot || periodOf(fromSlot.slot_index) !== livePeriod()) return false;
  const timerState = readTimer();
  if (!timerState || timerState.pausedAt != null) return false;
  const periodSecs = (state.matchData.match.quarter_length_mins || 10) * 60;
  return timerElapsedSecs(timerState) >= periodSecs - 30;
}

document.getElementById("btn-new-period-reset").addEventListener("click", startViewedPeriod);

function startViewedPeriod() {
  // Commit: the viewed period becomes the live one. Advance liveSlot, persist it
  // (this is the only progress write now), and reset the clock for the new period.
  state.liveSlot = state.currentSlot;
  state.matchData.match.current_slot = state.currentSlot;
  withSaveToast(() => api.updateProgress(state.matchData.match.id, state.currentSlot));
  resetMatchTimer();
  state.newPeriodHintSlot = state.currentSlot;
  document.getElementById("new-period-hint").hidden = true;
  render();
}

document.getElementById("btn-new-period-dismiss").addEventListener("click", () => {
  // Just browsing — leave the live period where it is, only suppress the prompt here.
  state.newPeriodHintSlot = state.currentSlot;
  document.getElementById("new-period-hint").hidden = true;
});

// ── Start match ───────────────────────────────────────────────────────────────
async function doStartMatch() {
  if (!can("run_matchday")) return;
  try {
    const started = await api.startMatch(state.matchData.match.id);
    state.matchStarted = true;
    state.matchData.match.status = "in_progress";
    state.matchData.match.controller = started.controller || null;
    state.controller = started.controller || null;
    state.matchData.match.current_slot = 0;
    state.liveSlot = 0;             // first period is live
    state.currentSlot = 0;          // kick off at the first slot regardless of plan-review position
    state.newPeriodHintSlot = null; // clear any dismissed-hint state from a previous match
    beginMatchTimer();
    render();
    // First live match: the intro first, then the goal tip (its 6s timer would
    // otherwise run out behind the intro).
    maybeIntro("first-live").then(showGoalTip);
  } catch (err) {
    // Someone else started it first → the lost-control handler is already
    // switching this device to the live view; no alert on top of that.
    if (err.code !== "not_controller") alert("Could not start match: " + err.message);
  }
}

// ── One device runs a live match ────────────────────────────────────────────────
// Everyone else who opens it watches: read-only, refreshed every few seconds, with a
// banner saying who has it. Anyone allowed to run the match can Take control (so a
// dead phone never locks the team out); the device that had it finds out on its
// next save (409 → onLostControl below) and drops to this same view.
const WATCH_INTERVAL_MS = 8000;
let watchInterval = null;

function updateControlBanner() {
  const banner = document.getElementById("control-banner");
  banner.hidden = !state.watching;
  if (!state.watching) return;
  const c = state.controller;
  document.getElementById("control-banner-text").textContent =
    !c ? "● Live — view only"
      : c.same_account ? "● Live on your other device"
        : `● ${c.name} is running this match`;
  // Only someone who could run this match is offered control of it.
  document.getElementById("btn-take-control").hidden = !c || state.matchData?.match?.can_edit === false;
}

function syncWatch() {
  clearInterval(watchInterval);
  watchInterval = state.watching ? setInterval(pollWatchedMatch, WATCH_INTERVAL_MS) : null;
}

async function pollWatchedMatch() {
  const id = state.matchData?.match?.id;
  const onPitch = () => !document.getElementById("screen-pitch").hidden && state.matchData?.match?.id === id;
  if (!state.watching || id == null || !onPitch()) { clearInterval(watchInterval); watchInterval = null; return; }
  if (document.hidden) return;
  const data = await api.getMatch(id).catch(() => null);
  if (!data || !state.watching || !onPitch()) return;  // offline blip, or the coach moved on meanwhile

  const status = data.match?.status;
  if (status === "completed") { showToast("Full time."); enterFulltimeView(data); return; }
  if (status === "planned") { showToast("The match went back to the plan."); enterReviewView(data); return; }

  // Keep the viewer's place: follow the live period if they were on it, otherwise
  // leave them browsing where they were.
  const following = state.currentSlot === state.liveSlot;
  const viewed = state.currentSlot;
  const onReport = state.showingReport;
  loadMatchData(data);
  if (!following) state.currentSlot = Math.min(viewed, data.slots.length - 1);
  adoptServerTimer(data);
  resumeMatchTimer();
  updateControlBanner();
  syncWatch();
  if (onReport) { state.showingReport = true; renderReport(); } else { render(); }
}

document.getElementById("btn-take-control").addEventListener("click", async () => {
  const id = state.matchData?.match?.id;
  const c = state.controller;
  if (id == null || !c) return;
  const theirs = c.same_account ? "Your other device" : `${c.name}'s device`;
  if (!confirm(`Take control of this match?\n\n${theirs} will switch to view-only.`)) return;
  try {
    const data = await api.takeControl(id);
    state.matchData = data;                  // so the timer key resolves for this match
    adoptServerTimer(data, { force: true }); // carry on from the clock as it stands
    enterPitchView(data);
    showToast("You're now running this match.");
  } catch (err) {
    alert("Could not take control: " + err.message);
  }
});

// A save was refused because another device now runs this match.
let handlingLostControl = false;
setLostControlHandler(async (err) => {
  const id = state.matchData?.match?.id;
  if (handlingLostControl || id == null || document.getElementById("screen-pitch").hidden) return;
  handlingLostControl = true;
  try {
    const d = err.detail || {};
    showToast(d.same_account
      ? "This match is now being run on your other device."
      : `${d.controller_name || "Another coach"} is now running this match.`);
    const data = await api.getMatch(id).catch(() => null);
    if (data && state.matchData?.match?.id === id) {
      state.matchData = data;
      adoptServerTimer(data, { force: true });
      enterPitchView(data);
    }
  } finally {
    handlingLostControl = false;
  }
});

// Goals are saved as they happen during a live match (not only at full time), so a
// viewer sees them and nothing is lost if this phone dies and another takes over.
let goalSaveTimer = null;
function queueLiveGoalSave() {
  const match = state.matchData?.match;
  if (!match || match.status !== "in_progress" || !can("run_matchday")) return;
  clearTimeout(goalSaveTimer);
  goalSaveTimer = setTimeout(() => {
    if (state.matchData?.match?.id !== match.id || !can("run_matchday")) return;
    api.saveGoals(match.id, state.goalCounts, match.opponent_goals || 0, null, state.ownGoals || 0).catch(() => {});
  }, 700);
}

function showGoalTip() {
  const tip = document.getElementById("goal-tip");
  tip.hidden = false;
  clearTimeout(showGoalTip._timer);
  showGoalTip._timer = setTimeout(() => { tip.hidden = true; }, 6000);
}

document.getElementById("btn-goal-tip-dismiss").addEventListener("click", () => {
  document.getElementById("goal-tip").hidden = true;
  clearTimeout(showGoalTip._timer);
});

document.getElementById("btn-return-plan").addEventListener("click", async () => {
  try {
    await api.unstartMatch(state.matchData.match.id);
    state.matchStarted = false;
    state.matchData.match.status = "planned";
    state.liveSlot = 0;
    clearMatchTimer();
    render();
  } catch (err) {
    alert("Could not return to plan review: " + err.message);
  }
});

// ── Player removal ─────────────────────────────────────────────────────────────
function openPlayerActionMenu(player, { bench = false, posKey = null } = {}) {
  if (!can("run_matchday")) return;
  state.pendingActionPlayer = player;
  state.pendingActionPos = posKey;  // set = on the pitch in the viewed slot
  document.getElementById("player-action-title").textContent = player.name;
  // Goals belong to the live period; a bench player can't score.
  document.getElementById("btn-action-goal").hidden = bench || !canRecordGoalHere();
  document.getElementById("player-action-overlay").hidden = false;
}

function openReinstateOverlay(player) {
  if (!can("run_matchday")) return;
  state.pendingActionPlayer = player;
  document.getElementById("reinstate-title").textContent = player.name;
  document.getElementById("reinstate-info").textContent =
    `${player.name} was removed from the match. Reinstate them from slot ${state.currentSlot + 1} onward?`;
  document.getElementById("reinstate-overlay").hidden = false;
}

document.getElementById("btn-action-cancel").addEventListener("click", () => {
  document.getElementById("player-action-overlay").hidden = true;
  state.pendingActionPlayer = null;
});

document.getElementById("btn-action-goal").addEventListener("click", () => {
  document.getElementById("player-action-overlay").hidden = true;
  if (state.pendingActionPlayer) {
    state.goalCounts[state.pendingActionPlayer.name] = (state.goalCounts[state.pendingActionPlayer.name] || 0) + 1;
    queueLiveGoalSave();
    if (navigator.vibrate) navigator.vibrate(80);
    celebrateGoal();
    render();
  }
  state.pendingActionPlayer = null;
});

document.getElementById("btn-action-remove").addEventListener("click", async () => {
  document.getElementById("player-action-overlay").hidden = true;
  if (!state.pendingActionPlayer || !state.matchData) { state.pendingActionPlayer = null; return; }

  const player = state.pendingActionPlayer;
  const posKey = state.pendingActionPos;
  state.pendingActionPlayer = null;
  state.pendingActionPos = null;

  // On the pitch with someone on the bench: ask who comes on first, so the rest
  // of the current line-up stays exactly as it is (see openInjuryPicker).
  const benchNow = (state.matchData.slots[state.currentSlot]?.bench || [])
    .filter(p => !(String(p.id) in state.removedPlayers));
  if (posKey && benchNow.length) {
    openInjuryPicker(player, posKey, benchNow);
    return;
  }
  await removeFromMatch(player, state.currentSlot);
});

// "Who comes on for X?" — the injured/leaving player is swapped for the chosen
// bench player in the current slot (locked, so nobody else moves), then removed
// from the NEXT slot on, which is all the engine re-plans. Removing them from the
// current slot directly would let the engine reshuffle the other players mid-period.
function openInjuryPicker(player, posKey, bench) {
  document.getElementById("swap-title").textContent = `Who comes on for ${player.name}?`;
  const list = document.getElementById("swap-list");
  list.innerHTML = "";
  bench.forEach(p => {
    const count = slotCountForPlayer(p.name);
    const li = document.createElement("li");
    li.className = "swap-item";
    li.innerHTML = `<span class="swap-name">${p.name}</span><span class="swap-pos">Bench · ${count} slot${count !== 1 ? "s" : ""}</span>`;
    li.addEventListener("click", async () => {
      document.getElementById("swap-overlay").hidden = true;
      const slotIndex = state.currentSlot;
      const statusEl = document.getElementById("adjust-status");
      statusEl.textContent = "Making the sub…";
      statusEl.hidden = false;
      try {
        const lockAll = state.matchData.slots.map(sl => sl.slot_index);
        const result = await api.adjustRotation(
          state.matchData.match.id, { [slotIndex]: { [posKey]: p.id } }, lockAll,
        );
        state.matchData.slots = result.slots;
        state.lockedSlots.add(slotIndex);
      } catch (err) {
        statusEl.hidden = true;
        alert("Could not make the sub: " + err.message);
        return;
      }
      await removeFromMatch(player, slotIndex + 1);
    });
    list.appendChild(li);
  });
  document.getElementById("swap-overlay").hidden = false;
}

async function removeFromMatch(player, fromSlot) {
  const statusEl = document.getElementById("adjust-status");
  statusEl.hidden = false;
  try {
    statusEl.textContent = "Regenerating plan…";
    const result = await api.removePlayer(state.matchData.match.id, player.id, fromSlot);
    statusEl.hidden = true;
    state.removedPlayers = result.removed_players || {};
    state.matchData.slots = result.slots;
    state.matchData.warnings = result.warnings;
    render();
    showFairnessInfo(result.fairness_warnings);
  } catch (err) {
    statusEl.hidden = true;
    alert("Could not remove player: " + err.message);
  }
}

document.getElementById("btn-reinstate-cancel").addEventListener("click", () => {
  document.getElementById("reinstate-overlay").hidden = true;
  state.pendingActionPlayer = null;
});

document.getElementById("btn-reinstate-confirm").addEventListener("click", async () => {
  document.getElementById("reinstate-overlay").hidden = true;
  if (!state.pendingActionPlayer || !state.matchData) { state.pendingActionPlayer = null; return; }

  const player = state.pendingActionPlayer;
  state.pendingActionPlayer = null;

  const statusEl = document.getElementById("adjust-status");
  statusEl.hidden = false;
  try {
    statusEl.textContent = "Regenerating plan…";
    const result = await api.reinstatePlayer(state.matchData.match.id, player.id);
    statusEl.hidden = true;
    state.removedPlayers = result.removed_players || {};
    state.matchData.slots = result.slots;
    state.matchData.warnings = result.warnings;
    render();
    showFairnessInfo(result.fairness_warnings);
  } catch (err) {
    statusEl.hidden = true;
    alert("Could not reinstate player: " + err.message);
  }
});

// ── Edit mode (adjust plan) ────────────────────────────────────────────────────
document.getElementById("btn-adjust").addEventListener("click", () => {
  if (!can("edit_plan")) return;
  const finishing = state.editMode; // was tinkering; this click finishes
  state.editMode = !state.editMode;
  const btn = document.getElementById("btn-adjust");
  btn.textContent = state.editMode ? "Done" : "Tinker";
  render();
  if (finishing) showToast("Sorted. Plan updated.");
  else maybeIntro("first-tinker");
});

// Explicit, following-only recalculation. Local edits never touch other slots;
// this deliberately reflows every slot AFTER the one being viewed, keeping the
// current slot and everything before it exactly as the coach left them.
document.getElementById("btn-recalc-following").addEventListener("click", async () => {
  if (!state.matchData) return;
  const pivot = state.currentSlot;
  if (pivot >= state.matchData.slots.length - 1) {
    showToast("No later slots to recalculate.");
    return;
  }
  const label = (state.matchData.match.period_label || "Quarter").toLowerCase();
  if (!confirm(`Recalculate every slot after this one? The current ${label} and everything before it stay as they are.`)) return;

  // Lock the viewed slot + all earlier slots; leave later ones unlocked so the
  // engine regenerates ONLY the following slots.
  const locked = state.matchData.slots
    .map(s => s.slot_index)
    .filter(i => i <= pivot);

  const statusEl = document.getElementById("adjust-status");
  statusEl.textContent = "Regenerating following slots…";
  statusEl.hidden = false;
  try {
    const result = await api.adjustRotation(state.matchData.match.id, {}, locked);
    statusEl.hidden = true;
    // Slots after the pivot were regenerated, so any coach edits there are gone —
    // drop them from the edited set; edits at/before the pivot are preserved.
    state.lockedSlots = new Set([...state.lockedSlots].filter(i => i <= pivot));
    applyAdjustResult(result);
    warnIfUnderSlotted();
  } catch (err) {
    statusEl.hidden = true;
    alert("Could not recalculate: " + err.message);
  }
});

// ── Late withdrawal / add back ─────────────────────────────────────────────────
// "Player unavailable": a child calls in sick on the morning, after the coach has
// tinkered the plan. "Add a player": they turn up after all (or someone extra
// does). Instead of regenerating (which would throw the tinkering away), the
// server changes only the spots it must. The coach sees exactly what will change
// first. In a tournament the change can cover every match still to play.
const withdrawFlow = { ctx: null, mode: "out", player: null, scope: "match", res: null };

function planPlayers(md) {
  const byId = new Map();
  md.slots.forEach(s => {
    Object.values(s.lineup).forEach(p => p && byId.set(p.id, p));
    (s.bench || []).forEach(p => byId.set(p.id, p));
  });
  return [...byId.values()].sort((a, b) => a.name.localeCompare(b.name));
}

function closeWithdraw() {
  document.getElementById("withdraw-overlay").hidden = true;
  Object.assign(withdrawFlow, { ctx: null, player: null, res: null });
}

async function openWithdrawPicker(ctx, mode = "out") {
  if (!can("edit_plan")) return;
  Object.assign(withdrawFlow, {
    ctx, mode, player: null, res: null,
    scope: ctx.md.match.tournament_id ? "tournament" : "match",
  });
  const out = mode === "out";
  document.getElementById("withdraw-title").textContent =
    out ? "Who can't make it?" : "Who's playing after all?";
  document.getElementById("withdraw-subtitle").textContent = out
    ? "Only their spots change. The rest of your plan stays as it is."
    : "They take over a few spots from whoever plays most. The rest of your plan stays as it is.";
  document.getElementById("withdraw-actions").hidden = true;
  document.getElementById("withdraw-scope").hidden = true;
  const list = document.getElementById("withdraw-list");
  list.innerHTML = "";
  document.getElementById("withdraw-overlay").hidden = false;

  let people;
  if (out) {
    people = planPlayers(ctx.md);
  } else {
    list.innerHTML = `<li class="swap-item withdraw-note">Loading the squad…</li>`;
    try {
      people = await api.addablePlayers(ctx.matchId);
    } catch (err) {
      closeWithdraw();
      alert("Could not load the squad: " + err.message);
      return;
    }
    if (withdrawFlow.ctx !== ctx) return;
    list.innerHTML = "";
    if (!people.length) {
      list.innerHTML = `<li class="swap-item withdraw-note">Everyone in the squad is already in this match.</li>`;
      return;
    }
  }
  people.forEach(p => {
    const li = document.createElement("li");
    li.className = "swap-item";
    const n = out ? slotCountForPlayer(p.name, ctx.md) : null;
    li.innerHTML = `<span class="swap-name"></span><span class="swap-pos">${
      n == null ? "" : `${n} slot${n !== 1 ? "s" : ""}`}</span>`;
    li.querySelector(".swap-name").textContent = p.name;
    li.addEventListener("click", () => { withdrawFlow.player = p; previewWithdraw(); });
    list.appendChild(li);
  });
}

function describeWithdrawChange(c, who) {
  const pos = displayPos(c.position);
  switch (c.reason) {
    case "keeper":
      if (c.from_position) return `${c.player_in} goes in goal (moves from ${displayPos(c.from_position)})`;
      if (c.player_out && c.player_out !== who) return `${c.player_in} goes in goal, ${c.player_out} comes off`;
      return `${c.player_in} goes in goal`;
    case "balance":
      return `${c.player_in} on for ${c.player_out} at ${pos}, to keep game time even`;
    case "share":
      return `${c.player_in} plays ${pos} instead of ${c.player_out}`;
    case "fill":
      return c.from_position === "GK"
        ? `${c.player_in} comes out of goal to play ${pos}`
        : `${c.player_in} plays ${pos} (you were a player short)`;
    default:  // cover
      if (!c.player_in) return `${pos}: nobody left on the bench, so you play one short`;
      if (c.from_position === "GK") return `${c.player_in} comes out of goal to play ${pos}`;
      return `${c.player_in} plays ${pos}`;
  }
}

function matchHeading(m) {
  const n = m.match_number ? `Match ${m.match_number}` : "Match";
  return m.opponent ? `${n} · vs ${m.opponent}` : n;
}

function renderWithdrawChanges(list, block, md, who, { heading = null } = {}) {
  if (heading) {
    const h = document.createElement("li");
    h.className = "swap-item withdraw-match-head";
    h.textContent = heading;
    list.appendChild(h);
  }
  block.changes.forEach(c => {
    const li = document.createElement("li");
    li.className = "swap-item withdraw-change";
    li.innerHTML = `<span class="withdraw-when"></span><span class="withdraw-what"></span>`;
    li.querySelector(".withdraw-when").textContent = slotSwapLabel(c.slot_index, md);
    li.querySelector(".withdraw-what").textContent = describeWithdrawChange(c, who);
    list.appendChild(li);
  });
  if (!block.changes.length) {
    const li = document.createElement("li");
    li.className = "swap-item withdraw-note";
    li.textContent = `No changes. ${who} starts on the bench, as game time is already even.`;
    list.appendChild(li);
  }
  const gains = (block.fairness_warnings || []).filter(f => f.diff !== 0);
  if (gains.length) {
    const li = document.createElement("li");
    li.className = "swap-item withdraw-note";
    li.textContent = "Game time: " + gains.map(f => `${f.player} ${f.before} → ${f.after}`).join(", ");
    list.appendChild(li);
  }
  if ((block.warnings || []).some(w => w.startsWith("Not enough players"))) {
    const li = document.createElement("li");
    li.className = "swap-item withdraw-note withdraw-warn";
    li.textContent = "You'll be a player short at times. Everyone else is already on the pitch.";
    list.appendChild(li);
  }
}

function requestWithdraw(preview) {
  const { ctx, mode, player, scope } = withdrawFlow;
  const add = mode === "in";
  if (scope === "tournament") {
    return api.tournamentWithdraw(ctx.md.match.tournament_id, player.id, { add, preview });
  }
  return add ? api.addBackPlayer(ctx.matchId, player.id, preview)
    : api.withdrawPlayer(ctx.matchId, player.id, preview);
}

async function previewWithdraw() {
  const { ctx, player, mode, scope } = withdrawFlow;
  if (!ctx || !player) return;
  const list = document.getElementById("withdraw-list");
  list.innerHTML = `<li class="swap-item withdraw-note">Working out the changes…</li>`;
  document.getElementById("withdraw-actions").hidden = true;
  const scopeEl = document.getElementById("withdraw-scope");
  scopeEl.hidden = !ctx.md.match.tournament_id;
  scopeEl.querySelectorAll(".withdraw-scope-btn").forEach(b =>
    b.classList.toggle("active", b.dataset.scope === scope));

  let res;
  try {
    res = await requestWithdraw(true);
  } catch (err) {
    if (scope === "tournament" && /No matches still to play/.test(err.message)) {
      withdrawFlow.scope = "match";  // only this match needs it
      previewWithdraw();
      return;
    }
    closeWithdraw();
    alert("Could not work out the changes: " + err.message);
    return;
  }
  if (withdrawFlow.ctx !== ctx || withdrawFlow.player !== player || withdrawFlow.scope !== scope) return;
  withdrawFlow.res = res;

  const out = mode === "out";
  document.getElementById("withdraw-title").textContent =
    out ? `${player.name} can't make it` : `${player.name} is playing`;
  list.innerHTML = "";
  if (scope === "tournament") {
    const n = res.matches.length;
    document.getElementById("withdraw-subtitle").textContent =
      `${n} match${n !== 1 ? "es" : ""} still to play. Nothing else moves.`;
    res.matches.forEach(m =>
      renderWithdrawChanges(list, m, m, player.name, { heading: matchHeading(m.match) }));
  } else {
    const n = res.changes.length;
    document.getElementById("withdraw-subtitle").textContent =
      `${n} change${n !== 1 ? "s" : ""} to your plan. Nothing else moves.`;
    renderWithdrawChanges(list, res, ctx.md, player.name);
  }
  document.getElementById("btn-withdraw-confirm").textContent =
    out ? "Take them out" : "Add them";
  document.getElementById("withdraw-actions").hidden = false;
}

document.querySelectorAll("#withdraw-scope .withdraw-scope-btn").forEach(btn =>
  btn.addEventListener("click", () => {
    if (!withdrawFlow.player || withdrawFlow.scope === btn.dataset.scope) return;
    withdrawFlow.scope = btn.dataset.scope;
    previewWithdraw();
  }));

document.getElementById("btn-withdraw-confirm").addEventListener("click", async () => {
  const { ctx, player, mode, scope } = withdrawFlow;
  if (!ctx || !player) return;
  const btn = document.getElementById("btn-withdraw-confirm");
  btn.disabled = true;
  try {
    const res = await requestWithdraw(false);
    closeWithdraw();
    // This match's new plan: the single response, or its entry in the tournament's.
    const mine = scope === "tournament"
      ? res.matches.find(m => m.match.id === ctx.matchId) : res;
    if (mine) {
      ctx.md.slots = mine.slots;
      ctx.md.warnings = mine.warnings;
      ctx.md.tinkered = true;
      [...new Set(mine.changes.map(c => c.slot_index))].forEach(i => ctx.onEdited?.(i));
    }
    if (scope === "tournament" && state.reviewMode === "tournament-all"
        && document.getElementById("screen-review").offsetParent !== null) {
      enterTournamentReview(ctx.md.match.tournament_id);  // every card changed
    } else {
      ctx.rerender();
    }
    const n = scope === "tournament" ? res.matches.length : null;
    const where = n ? ` from ${n} match${n !== 1 ? "es" : ""}` : "";
    showToast(mode === "out"
      ? `${player.name} taken out${where}. The rest is as you left it.`
      : `${player.name} added${n ? ` to ${n} match${n !== 1 ? "es" : ""}` : ""}. The rest is as you left it.`);
  } catch (err) {
    alert("Could not save the change: " + err.message);
  } finally {
    btn.disabled = false;
  }
});
document.getElementById("btn-withdraw-back").addEventListener("click", () => {
  if (withdrawFlow.ctx) openWithdrawPicker(withdrawFlow.ctx, withdrawFlow.mode);
});
document.getElementById("btn-withdraw-cancel").addEventListener("click", closeWithdraw);
document.getElementById("btn-withdraw-pitch").addEventListener("click", () => {
  if (state.matchData) openWithdrawPicker(pitchSwapCtx(), "out");
});
document.getElementById("btn-addback-pitch").addEventListener("click", () => {
  if (state.matchData) openWithdrawPicker(pitchSwapCtx(), "in");
});
document.getElementById("btn-review-withdraw").addEventListener("click", () => {
  if (state.matchData) openWithdrawPicker(reviewSwapCtx(), "out");
});
document.getElementById("btn-review-addback").addEventListener("click", () => {
  if (state.matchData) openWithdrawPicker(reviewSwapCtx(), "in");
});

document.getElementById("btn-swap-cancel").addEventListener("click", () => {
  document.getElementById("swap-overlay").hidden = true;
  state.pendingSwap = null;
});

document.getElementById("btn-fairness-cancel").addEventListener("click", () => {
  document.getElementById("fairness-overlay").hidden = true;
});

// ctx is a swap context (pitchSwapCtx / reviewSwapCtx / a tournament-card ctx) —
// it names which plan the swap edits and how to re-render afterwards.
function openSwapPicker(ctx, slotIndex, posKey, currentPlayerName) {
  state.pendingSwap = { ctx, slotIndex, posKey, currentPlayerName };
  const slot = ctx.md.slots[slotIndex];

  // Reminder of exactly who is being replaced, and from where.
  document.getElementById("swap-title").textContent = `Replace ${currentPlayerName}`;
  document.getElementById("swap-subtitle").textContent =
    `${slotSwapLabel(slotIndex, ctx.md)} · ${displayPos(posKey)}`;
  const list = document.getElementById("swap-list");
  list.innerHTML = "";

  const countLabel = (name) => {
    const n = slotCountForPlayer(name, ctx.md);
    return `${n} slot${n !== 1 ? "s" : ""}`;
  };

  // 1) Bench players for THIS slot first — the usual sub — highlighted, since
  //    bringing someone on is the common case.
  slot.bench.forEach(p => {
    const li = document.createElement("li");
    li.className = "swap-item swap-item-bench";
    li.innerHTML = `<span class="swap-tag">Bench</span><span class="swap-name">${p.name}</span><span class="swap-pos">${countLabel(p.name)}</span>`;
    li.addEventListener("click", () => executeSwap(p.id, p.name));
    list.appendChild(li);
  });

  // 2) Other players already on the pitch this slot — a position rearrange —
  //    ordered GK → DEF → MID → ATT (the formation's own row order).
  const order = positionRows(ctx.md.match.formation || "1-2-1").map(r => r.key);
  const posRank = (pos) => { const i = order.indexOf(pos); return i === -1 ? 999 : i; };
  Object.entries(slot.lineup)
    .filter(([, p]) => p.name !== currentPlayerName)
    .sort((a, b) => posRank(a[0]) - posRank(b[0]))
    .forEach(([pos, p]) => {
      const li = document.createElement("li");
      li.className = "swap-item";
      li.innerHTML = `<span class="swap-name">${p.name}</span><span class="swap-pos">${displayPos(pos)} · ${countLabel(p.name)}</span>`;
      li.addEventListener("click", () => executeSwap(p.id, p.name));
      list.appendChild(li);
    });

  document.getElementById("swap-overlay").hidden = false;
}

async function executeSwap(newPlayerId, newPlayerName) {
  document.getElementById("swap-overlay").hidden = true;
  if (!state.pendingSwap) return;

  const { ctx, slotIndex, posKey } = state.pendingSwap;
  const slot = ctx.md.slots[slotIndex];

  // Build the edit: figure out if this is a bench swap or position swap
  const edits = {};
  const isOnPitch = Object.entries(slot.lineup).find(([, p]) => p.name === newPlayerName);

  if (isOnPitch) {
    // Position-only swap: both players already in this slot, swap positions.
    // Include both positions in the edit so the backend persists the change.
    const [otherPos] = isOnPitch;
    const currentPlayer = slot.lineup[posKey];
    edits[slotIndex] = { [posKey]: newPlayerId, [otherPos]: currentPlayer.id };
  } else {
    // Bench swap: replace current player with bench player
    edits[slotIndex] = { [posKey]: newPlayerId };
  }

  const statusEl = document.getElementById("adjust-status");
  statusEl.textContent = "Saving edit…";
  statusEl.hidden = false;

  // A tinker edit is a purely LOCAL swap: lock every slot so the engine never
  // rewrites slots the coach didn't touch. To reflow later slots deliberately,
  // the coach uses the explicit "Recalculate rest of match" button.
  const slotsToLock = ctx.md.slots.map(s => s.slot_index);

  try {
    const result = await api.adjustRotation(ctx.matchId, edits, slotsToLock);
    statusEl.hidden = true;
    applySwapResult(ctx, result, slotIndex);
  } catch (err) {
    statusEl.hidden = true;
    alert("Could not adjust: " + err.message);
  }
  state.pendingSwap = null;
}

// ── Opposition own goals (count for us, no named scorer) ─────────────────────────
// Live quick-record on the pitch: mirrors per-player goal gating. Saved as it happens
// in a live match (like player goals — queueLiveGoalSave), so a watching device or
// one taking over sees it; the save points (End Match, leaving the pitch, Full Time)
// write it too.
document.getElementById("btn-record-og").addEventListener("click", () => {
  if (!canRecordGoalHere() || !confirmGoalEdit()) return;
  state.ownGoals = (state.ownGoals || 0) + 1;
  queueLiveGoalSave();
  if (navigator.vibrate) navigator.vibrate(80);
  celebrateGoal();
  showToast(`Own goal (opposition) — ${state.ownGoals} for us.`);
  render();
});

function fillFairnessList(warnings) {
  const list = document.getElementById("fairness-list");
  list.innerHTML = "";
  warnings.forEach(w => {
    const li = document.createElement("li");
    li.className = "fairness-item";
    const cls = w.diff < 0 ? "fairness-loss" : "fairness-gain";
    const verb = w.diff < 0 ? "loses" : "gains";
    li.innerHTML = `${w.player} <span class="${cls}">${verb} ${Math.abs(w.diff)} slot${Math.abs(w.diff) !== 1 ? "s" : ""}</span> (${w.before} → ${w.after})`;
    list.appendChild(li);
  });
}

// Non-blocking: after a local tinker edit or a recalculate, surface anything the
// edit just introduced — someone out of position, a long bench spell, or a widened
// game-time gap. The edit has already applied; this only tells the coach.
function warnIfUnderSlotted() {
  const flags = planFlags();
  if (!flags.any) return;
  const lines = planFlagLines(flags);
  const summary = lines.length === 1
    ? lines[0].replace(/<[^>]+>/g, "")
    : `${lines.length} things to check — see the plan review`;
  // No alarm marker when the only thing to report is a gap the coach asked for.
  showToast(flags.level === "info" ? summary : `⚠ ${summary}`, { duration: 6000 });
}

// Informational variant: the recalculation has already been applied (e.g. after
// removing or reinstating a player) — show who gained/lost time, no decision needed
function showFairnessInfo(warnings) {
  if (!warnings || warnings.length === 0) return;
  fillFairnessList(warnings);
  document.getElementById("btn-fairness-cancel").hidden = true;
  const confirmBtn = document.getElementById("btn-fairness-confirm");
  confirmBtn.textContent = "OK";
  const handler = () => {
    document.getElementById("fairness-overlay").hidden = true;
    document.getElementById("btn-fairness-cancel").hidden = false;
    confirmBtn.textContent = "Apply anyway";
    confirmBtn.removeEventListener("click", handler);
  };
  confirmBtn.addEventListener("click", handler);
  document.getElementById("fairness-overlay").hidden = false;
}

function applyAdjustResult(result) {
  state.matchData.slots = result.slots;
  state.matchData.warnings = result.warnings;
  // Every caller here is a coach-initiated adjustment. Marked on matchData too,
  // so re-entering the review screen (which re-reads that object) keeps it.
  state.planTinkered = true;
  state.matchData.tinkered = true;
  // NB: `state.lockedSlots` tracks *coach-edited* slots (drives the LOCKED badge),
  // NOT the transport lock set we send to the API. Since every tinker edit now
  // locks all slots on the wire, result.locked_slots is always "all" and must not
  // be copied here — callers maintain lockedSlots explicitly.
  render();
}

// Save goals when leaving pitch view via back button (no opponent goals known yet)
async function saveGoalsIfNeeded() {
  if (!state.matchData || !state.matchData.match.id) return;
  if (!can("run_matchday")) return;  // assistants view read-only — nothing to save
  const hasGoals = Object.values(state.goalCounts).some(v => v > 0) || state.ownGoals > 0;
  if (hasGoals) {
    await withSaveToast(() => api.saveGoals(state.matchData.match.id, state.goalCounts, state.matchData.match.opponent_goals || 0, state.hideScore, state.ownGoals));
  }
}

document.getElementById("btn-pitch-back").addEventListener("click", async () => {
  stopTimerTicker();
  await saveGoalsIfNeeded();
  if (state.pitchBackContext === "tournament" && state.activeTournamentId) {
    loadTournamentLobby(state.activeTournamentId);
  } else {
    loadHome();
  }
});

// ── Full time screen ───────────────────────────────────────────────────────────
// Paint the Full Time scoreline from the current goal tallies, honouring the
// FA "hide score" toggle: when on, both numbers show "X" (→ "X – X") and an
// explanatory caption appears; the scorer list is unaffected. Reads opponent
// goals live from the input so it stays in sync as the coach edits.
function renderFulltimeScoreline() {
  const ourGoals = Object.values(state.goalCounts).reduce((sum, n) => sum + n, 0) + (state.ownGoals || 0);
  const oppGoals = parseInt(document.getElementById("ft-opp-input").value) || 0;
  const isHome = (state.matchData?.match.home_away || "home") === "home";
  const hidden = !!state.hideScore;
  document.getElementById("ft-our-score").textContent = hidden ? "X" : (isHome ? ourGoals : oppGoals);
  document.getElementById("ft-their-score").textContent = hidden ? "X" : (isHome ? oppGoals : ourGoals);
  document.getElementById("ft-hidden-note").hidden = !hidden;
}

async function showFulltime() {
  const match = state.matchData.match;
  const ourGoals = Object.values(state.goalCounts).reduce((sum, n) => sum + n, 0) + (state.ownGoals || 0);
  const oppGoals = match.opponent_goals || 0;

  const isHome = (match.home_away || "home") === "home";
  const ourName = state.teamInfo.team_name || "My Team";
  const oppName = match.opponent || "Opponent";

  // Populate team blocks depending on home/away
  document.getElementById("ft-home-name").textContent = isHome ? ourName : oppName;
  document.getElementById("ft-away-name").textContent = isHome ? oppName : ourName;
  document.getElementById("ft-opp-input").value = oppGoals;
  document.getElementById("ft-own-count").textContent = state.ownGoals || 0;
  document.getElementById("ft-hide-score").checked = !!state.hideScore;
  renderFulltimeScoreline();

  // Team logo — our badge sits next to our team's name, whichever side we're on
  // (home block when home, away block when away). The opponent side shows initials.
  const homeTeam = isHome ? ourName : oppName;
  const awayTeam = isHome ? oppName : ourName;
  const setLogo = (el, ourSide, teamName) => {
    if (ourSide && state.teamInfo.team_logo) {
      el.innerHTML = `<img src="${state.teamInfo.team_logo}" alt="${ourName}" class="ft-logo-img" />`;
    } else {
      el.innerHTML = "";
      el.textContent = teamName.slice(0, 2).toUpperCase();
    }
  };
  setLogo(document.getElementById("ft-home-logo"), isHome, homeTeam);
  setLogo(document.getElementById("ft-away-logo"), !isHome, awayTeam);

  // Date + venue
  const date = new Date(match.date + "T12:00:00");
  const dateStr = date.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
  const venue = isHome ? "Home" : "Away";
  document.getElementById("ft-meta").textContent = `${dateStr}  ·  ${venue}`;

  // Goal scorers (+ a dim "Own goal" pill for opposition OGs that score for us)
  const scorers = Object.entries(state.goalCounts).filter(([, n]) => n > 0);
  const scorersSection = document.getElementById("ft-scorers-section");
  const scorersList = document.getElementById("ft-scorers-list");
  if (scorers.length > 0 || (state.ownGoals || 0) > 0) {
    scorers.sort((a, b) => b[1] - a[1]);
    let html = scorers.map(([name, n]) =>
      `<span class="ft-scorer">${name}${n > 1 ? ` (×${n})` : ""}</span>`
    ).join("");
    if ((state.ownGoals || 0) > 0) {
      html += `<span class="ft-scorer ft-scorer-og">Own goal${state.ownGoals > 1 ? ` (×${state.ownGoals})` : ""}</span>`;
    }
    scorersList.innerHTML = html;
    scorersSection.hidden = false;
  } else {
    scorersSection.hidden = true;
  }

  showScreen("screen-fulltime");
}

// Update score display live as opponent goals change
document.getElementById("ft-opp-input").addEventListener("input", () => {
  renderFulltimeScoreline();
});

// Own-goal stepper on the Full Time card. Saves immediately (like the hide-score
// toggle) so a shared/reopened match keeps the tally.
function stepFulltimeOwnGoals(delta) {
  state.ownGoals = Math.max(0, (state.ownGoals || 0) + delta);
  document.getElementById("ft-own-count").textContent = state.ownGoals;
  renderFulltimeScoreline();
  if (state.matchData?.match?.id) {
    const oppGoals = parseInt(document.getElementById("ft-opp-input").value) || 0;
    state.matchData.match.opponent_goals = oppGoals;
    withSaveToast(() => api.saveGoals(state.matchData.match.id, state.goalCounts, oppGoals, state.hideScore, state.ownGoals));
  }
}
document.getElementById("btn-ft-own-plus").addEventListener("click", () => stepFulltimeOwnGoals(1));
document.getElementById("btn-ft-own-minus").addEventListener("click", () => stepFulltimeOwnGoals(-1));

// "Hide score" toggle — FA guidance disallows publishing scores for U11 and
// below. Masks the scoreline (scorers stay) and persists per match so reopening
// to share keeps it hidden.
document.getElementById("ft-hide-score").addEventListener("change", async e => {
  state.hideScore = e.target.checked;
  renderFulltimeScoreline();
  if (state.matchData?.match.id) {
    state.matchData.match.hide_score = state.hideScore ? 1 : 0;
    const oppGoals = parseInt(document.getElementById("ft-opp-input").value) || 0;
    await withSaveToast(() => api.saveGoals(state.matchData.match.id, state.goalCounts, oppGoals, state.hideScore, state.ownGoals));
  }
});

document.getElementById("btn-ft-pitch").addEventListener("click", () => {
  // Browse the finished match's slots on the pitch; the "◀ Full Time" pill returns.
  enterPitchView(state.matchData);
});

document.getElementById("btn-ft-review").addEventListener("click", async () => {
  // Per-player stats for the finished match: slots, minutes and goals — not the
  // plan grid. Same aggregator as the tournament boards, so the numbers agree.
  const id = state.matchData?.match?.id;
  if (!id) return;
  const stats = await api.getMatchStats(id).catch(err => {
    alert("Could not load player stats: " + err.message);
    return null;
  });
  if (!stats) return;
  renderMatchStats(stats.players);
  document.getElementById("match-stats-overlay").hidden = false;
});

function renderMatchStats(players) {
  const listEl = document.getElementById("match-stats-list");
  listEl.innerHTML = "";
  const played = (players || []).filter(p => p.slots_played > 0);
  if (!played.length) {
    listEl.innerHTML = "<li class='empty-state'>No player data for this match</li>";
    return;
  }
  played.forEach(p => {
    const li = document.createElement("li");
    li.className = "stats-row";
    const goals = p.goals > 0 ? `<span class="stats-goals">⚽ ${p.goals}</span>` : "";
    li.innerHTML = `
      <span class="stats-name">${p.name}</span>
      ${goals}
      <span class="stats-mins">${p.minutes} min</span>
      <span class="stats-slots">${p.slots_played} slot${p.slots_played !== 1 ? "s" : ""}</span>
    `;
    listEl.appendChild(li);
  });
}

document.getElementById("btn-match-stats-close").addEventListener("click", () => {
  document.getElementById("match-stats-overlay").hidden = true;
});

document.getElementById("btn-ft-reopen").addEventListener("click", async () => {
  if (!state.planEditable) return;
  if (!confirm(
    "Reopen this match?\n\nIt goes back to the plan so you can edit, regenerate or start "
    + "it again. The score you recorded is kept."
  )) return;
  try {
    await api.reopenMatch(state.matchData.match.id);
    state.matchData.match.status = "planned";
    state.matchStarted = false;
    state.liveSlot = 0;
    clearMatchTimer();
    enterReviewView(state.matchData);
    showToast("Match reopened — edit or start it again.");
  } catch (err) {
    alert("Could not reopen the match: " + err.message);
  }
});

document.getElementById("btn-ft-done").addEventListener("click", async () => {
  const oppGoals = parseInt(document.getElementById("ft-opp-input").value) || 0;
  if (state.matchData?.match.id && can("run_matchday")) {
    await withSaveToast(() => api.saveGoals(state.matchData.match.id, state.goalCounts, oppGoals, state.hideScore, state.ownGoals));
  }
  if (state.pitchBackContext === "tournament" && state.activeTournamentId) {
    loadTournamentLobby(state.activeTournamentId);
  } else {
    loadHome();
  }
});

// ── Share result (canvas image) ───────────────────────────────────────────────
// Renders a shareable PNG that mirrors the on-screen Full Time card (same dark
// gradient, Signal-Lime "Full Time" badge + scorer pills, Space Mono scoreline,
// our badge on our side). Fonts are the page's already-loaded web fonts, so no
// network fetch happens at share time.
const _FONT_BODY = "Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif";
const _FONT_MONO = "'Space Mono', ui-monospace, SFMono-Regular, Menlo, monospace";

function _loadLogo(src) {
  if (!src) return Promise.resolve(null);
  return new Promise((resolve) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => resolve(null);
    img.src = src;
  });
}

function _roundRect(ctx, x, y, w, h, r) {
  const rr = Math.min(r, w / 2, h / 2);
  if (ctx.roundRect) { ctx.beginPath(); ctx.roundRect(x, y, w, h, rr); return; }
  ctx.beginPath();
  ctx.moveTo(x + rr, y);
  ctx.arcTo(x + w, y, x + w, y + h, rr);
  ctx.arcTo(x + w, y + h, x, y + h, rr);
  ctx.arcTo(x, y + h, x, y, rr);
  ctx.arcTo(x, y, x + w, y, rr);
  ctx.closePath();
}

async function buildResultBlob() {
  // Ensure the web fonts (Space Mono / Inter) are ready so canvas text matches
  // the Full Time card rather than falling back to a system font.
  if (document.fonts?.ready) { try { await document.fonts.ready; } catch (_) { /* draw anyway */ } }

  const match = state.matchData.match;
  const ourGoals = Object.values(state.goalCounts).reduce((sum, n) => sum + n, 0) + (state.ownGoals || 0);
  const oppGoals = parseInt(document.getElementById("ft-opp-input").value) || 0;
  const isHome = (match.home_away || "home") === "home";
  const ourName = state.teamInfo.team_name || "My Team";
  const oppName = match.opponent || "Opponent";
  const homeTeam = isHome ? ourName : oppName;
  const awayTeam = isHome ? oppName : ourName;
  const homeGoals = isHome ? ourGoals : oppGoals;
  const awayGoals = isHome ? oppGoals : ourGoals;

  const date = new Date(match.date + "T12:00:00");
  const dateStr = date.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
  const venue = isHome ? "Home" : "Away";
  const scorers = Object.entries(state.goalCounts).filter(([, n]) => n > 0).sort((a, b) => b[1] - a[1]);
  if ((state.ownGoals || 0) > 0) scorers.push(["Own goal", state.ownGoals]);

  const logoImg = await _loadLogo(state.teamInfo.team_logo);

  // Layout (logical px, 1:1 with the .ft-card CSS; canvas drawn at 2× for HiDPI).
  const SCALE = 2;
  const W = 540;
  const margin = 24;                 // backdrop around the card
  const padX = 22, padTop = 28, padBottom = 24;
  const cardX = margin, cardW = W - margin * 2;
  const contentX = cardX + padX, contentW = cardW - padX * 2;
  const centerX = W / 2;

  // Measure the scorer pills up front (needs a ctx) so we can size the canvas.
  const meas = document.createElement("canvas").getContext("2d");
  meas.font = "600 13px " + _FONT_BODY;
  const pillH = 26, pillGapX = 6, pillGapY = 8, pillPadX = 12;
  const pillItems = scorers.map(([name, n]) => {
    const label = n > 1 ? `${name} ×${n}` : name;
    return { label, w: Math.min(meas.measureText(label).width + pillPadX * 2, contentW) };
  });
  const pillRows = [];
  let row = [], rowW = 0;
  for (const it of pillItems) {
    const add = (row.length ? pillGapX : 0) + it.w;
    if (row.length && rowW + add > contentW) { pillRows.push({ items: row, w: rowW }); row = []; rowW = 0; }
    row.push(it); rowW += (row.length > 1 ? pillGapX : 0) + it.w;
  }
  if (row.length) pillRows.push({ items: row, w: rowW });
  const pillsH = pillRows.length ? pillRows.length * pillH + (pillRows.length - 1) * pillGapY : 0;

  // Section heights and total card height.
  const badgeH = 22, teamsH = 76, metaH = 18, titleH = 16;
  const scorersBlock = scorers.length ? 16 + titleH + 10 + pillsH : 0;
  const cardH = padTop + badgeH + 16 + teamsH + 14 + metaH + scorersBlock + padBottom;
  const H = cardH + margin * 2;

  const canvas = document.createElement("canvas");
  canvas.width = W * SCALE;
  canvas.height = H * SCALE;
  const ctx = canvas.getContext("2d");
  ctx.scale(SCALE, SCALE);

  // Backdrop (page bg) + card (gradient, rounded, soft shadow).
  ctx.fillStyle = BRAND.pitchDeep;
  ctx.fillRect(0, 0, W, H);
  const grad = ctx.createLinearGradient(cardX, margin, cardX + cardW, margin + cardH);
  grad.addColorStop(0, BRAND.pitchDeep);
  grad.addColorStop(1, BRAND.pitch);
  ctx.save();
  ctx.shadowColor = "rgba(0,0,0,0.4)";
  ctx.shadowBlur = 32;
  ctx.shadowOffsetY = 8;
  ctx.fillStyle = grad;
  _roundRect(ctx, cardX, margin, cardW, cardH, 18);
  ctx.fill();
  ctx.restore();

  const trunc = (text, font, maxW) => {
    ctx.font = font;
    if (ctx.measureText(text).width <= maxW) return text;
    while (text.length > 1 && ctx.measureText(text + "…").width > maxW) text = text.slice(0, -1);
    return text + "…";
  };

  let y = margin + padTop;

  // "FULL TIME" badge — Signal-Lime text on a translucent lime pill.
  ctx.font = "700 11px " + _FONT_BODY;
  if ("letterSpacing" in ctx) ctx.letterSpacing = "1.3px";
  const badgeLabel = "FULL TIME";
  const badgeTW = ctx.measureText(badgeLabel).width;
  const badgeW = badgeTW + 24, badgeYH = 22;
  ctx.fillStyle = matchdayAlpha(0.15);
  _roundRect(ctx, centerX - badgeW / 2, y, badgeW, badgeYH, 11);
  ctx.fill();
  ctx.fillStyle = BRAND.matchday;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(badgeLabel, centerX, y + badgeYH / 2 + 0.5);
  if ("letterSpacing" in ctx) ctx.letterSpacing = "0px";
  y += badgeH + 16;

  // Teams row: [logo+name] [score] [logo+name], vertically centred.
  const rowTop = y;
  const logoR = 24;
  const logoCY = rowTop + logoR;
  const nameCY = rowTop + logoR * 2 + 8 + 8;
  const scoreCY = rowTop + teamsH / 2 - 6;
  const sideW = contentW * 0.34;
  const leftCX = contentX + sideW / 2;
  const rightCX = contentX + contentW - sideW / 2;

  const drawTeam = (cx, ourSide, teamName) => {
    if (ourSide && logoImg) {
      ctx.save();
      ctx.beginPath();
      ctx.arc(cx, logoCY, logoR, 0, Math.PI * 2);
      ctx.clip();
      ctx.drawImage(logoImg, cx - logoR, logoCY - logoR, logoR * 2, logoR * 2);
      ctx.restore();
    } else {
      ctx.fillStyle = "rgba(255,255,255,0.1)";
      ctx.beginPath();
      ctx.arc(cx, logoCY, logoR, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = BRAND.chalk;
      ctx.font = "700 13px " + _FONT_BODY;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(teamName.slice(0, 2).toUpperCase(), cx, logoCY);
    }
    ctx.fillStyle = BRAND.chalk;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(trunc(teamName, "600 13px " + _FONT_BODY, sideW), cx, nameCY);
  };

  drawTeam(leftCX, isHome, homeTeam);
  drawTeam(rightCX, !isHome, awayTeam);

  // Scoreline — Space Mono, big numbers + a lighter separator. When the FA "hide
  // score" flag is set the numbers mask to "X" (→ "X – X"); scorers still print.
  const hideScore = !!state.hideScore;
  const homeStr = hideScore ? "X" : String(homeGoals);
  const awayStr = hideScore ? "X" : String(awayGoals);
  const numFont = "700 46px " + _FONT_MONO;
  const sepFont = "400 34px " + _FONT_MONO;
  ctx.font = numFont;
  const hw = ctx.measureText(homeStr).width;
  const aw = ctx.measureText(awayStr).width;
  ctx.font = sepFont;
  const sw = ctx.measureText("–").width;
  const g = 10;
  let sx = centerX - (hw + g + sw + g + aw) / 2;
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";
  ctx.font = numFont; ctx.fillStyle = BRAND.chalk; ctx.fillText(homeStr, sx, scoreCY); sx += hw + g;
  ctx.font = sepFont; ctx.fillStyle = chalkAlpha(0.4); ctx.fillText("–", sx, scoreCY); sx += sw + g;
  ctx.font = numFont; ctx.fillStyle = BRAND.chalk; ctx.fillText(awayStr, sx, scoreCY);

  y = rowTop + teamsH + 14;

  // Meta — date · venue (+ FA note when the score is masked).
  ctx.font = "400 12px " + _FONT_BODY;
  ctx.fillStyle = chalkAlpha(0.55);
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  const metaText = hideScore ? `${dateStr}  ·  ${venue}  ·  Score hidden (FA guidelines)` : `${dateStr}  ·  ${venue}`;
  ctx.fillText(metaText, centerX, y + metaH / 2);
  y += metaH;

  // Scorers — dim title + Signal-Lime pills, wrapped and centred.
  if (scorers.length) {
    y += 16;
    ctx.font = "600 12px " + _FONT_BODY;
    ctx.fillStyle = chalkAlpha(0.55);
    if ("letterSpacing" in ctx) ctx.letterSpacing = "0.6px";
    ctx.fillText("⚽ GOAL SCORERS", centerX, y + titleH / 2);
    if ("letterSpacing" in ctx) ctx.letterSpacing = "0px";
    y += titleH + 10;

    ctx.font = "600 13px " + _FONT_BODY;
    for (const r of pillRows) {
      let px = centerX - r.w / 2;
      for (const it of r.items) {
        ctx.fillStyle = matchdayAlpha(0.15);
        _roundRect(ctx, px, y, it.w, pillH, pillH / 2);
        ctx.fill();
        ctx.fillStyle = BRAND.matchday;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(it.label, px + it.w / 2, y + pillH / 2 + 0.5);
        px += it.w + pillGapX;
      }
      y += pillH + pillGapY;
    }
  }

  return new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
}

function downloadBlob(blob, filename) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

document.getElementById("btn-ft-share").addEventListener("click", async () => {
  const blob = await buildResultBlob();
  if (!blob) { showToast("Couldn't build the result image."); return; }
  const match = state.matchData.match;
  const isHome = (match.home_away || "home") === "home";
  const home = isHome ? (state.teamInfo.team_name || "My Team") : (match.opponent || "Opponent");
  const away = isHome ? (match.opponent || "Opponent") : (state.teamInfo.team_name || "My Team");
  const ourGoals = Object.values(state.goalCounts).reduce((sum, n) => sum + n, 0);
  const oppGoals = parseInt(document.getElementById("ft-opp-input").value) || 0;
  const hg = isHome ? ourGoals : oppGoals;
  const ag = isHome ? oppGoals : ourGoals;
  const filename = `FT-${match.date}.png`;
  const file = new File([blob], filename, { type: "image/png" });
  const title = `FT: ${home} ${hg}–${ag} ${away}`;
  // Prefer the native share sheet WITH the image. If files can't be shared
  // (most desktop browsers), fall back to a download so the image is always
  // delivered — the old text-only share path silently dropped the picture.
  if (navigator.canShare?.({ files: [file] })) {
    try {
      await navigator.share({ files: [file], title });
    } catch (e) {
      if (e.name !== "AbortError") downloadBlob(blob, filename);
    }
  } else {
    downloadBlob(blob, filename);
  }
});

document.getElementById("btn-ft-save").addEventListener("click", async () => {
  const blob = await buildResultBlob();
  if (!blob) { showToast("Couldn't build the result image."); return; }
  downloadBlob(blob, `FT-${state.matchData.match.date}.png`);
});

export { enterPitchView, enterManualAssignMode, openMatch, showScreen, enterReviewView, buildReviewCard, underSlotted, planGridData, positionRows, setReviewShare };

// ── Screen management (leaf helper, kept here to avoid a circular import
// between screens.js/season.js/tournament.js — every module needs it, and it
// has no dependency of its own) ────────────────────────────────────────────
function showScreen(id) {
  document.querySelectorAll(".screen").forEach(s => { s.hidden = true; });
  document.getElementById(id).hidden = false;
}
