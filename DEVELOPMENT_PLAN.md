# Level — Development Plan

> The **only** roadmap. Live work only: infra to-dos, **▶ Next up** (the ordered list), the
> backlog, decision points and risks. Shipped history lives in `docs/archive/CHANGELOG.md`;
> big decisions in `docs/adr/`; assistant-coach design in `docs/ASSISTANT_COACH_PLAN.md`.
> Restructured 2026-11-24 (was 522 lines of mostly history).

**State (2026-12-04):** everything through v1.1 multi-user, multi-team (T1.1), assistant
coaches P1–P2 (T3.2), What's new, the new-coach walkthrough, "make an assistant head coach",
the Help page (item 8), Tinker in the plan view (item 10) and finished-match stats + reopen
(item 12) is live on `app.keepthingslevel.com` for ~8 coaches (SW v81, `main` = `staging` at `a9a443d`).
648 tests collected. FA FutureFit articles are live on `keepthingslevel.com/blog/`, labelled
**"Coaching notes"** in the site nav (renamed from "Guides" 2026-11-26).
**Pick up next:** ▶ Next up item 11 (configurable slots per period — in build 2026-12-04).

## Lessons to keep (don't re-learn these)
- **Bench-run breaking:** reordering *selection* to favour players on a run cut runs but pushed
  9-player squads from 14% → 79% of plans with a >1-slot time gap. Only compensating swaps are
  allowed (playing time provably unchanged). Re-measure before touching it.
- **Coach-facing copy:** never say "violation"; a generated plan's flags use the quiet info tone,
  the ⚠ tone only after the coach has tinkered. Competitive mode stays selectable.
- **FA copy accuracy:** only FA-owned sources; never imply FA endorsement; the U6–U11 / U12–U16
  equal-time split is a county-guidance *club policy*, not an FA mandate.
- **DEF is not special** (owner, 2026-11-24) — unticked DEF = soft, like any position (ADR 0005).
- **CI installs from `uv.lock`** — unpinned `pip install` had CI red Sep–Nov 2026 on a FastAPI
  version production never ran. Never go back to an unpinned install.
- `mid_period_subs` / `max_subs` is a **soft** cap (fair time + full team win over it).

---
## To do — infrastructure follow-ups (added 2026-09-29)

Loose ends from moving the production database from Neon us-east-1 to London
(`aws-eu-west-2`) on 2026-09-29 (it was ~260ms per query from Railway Amsterdam).

- [x] **Create a `staging` branch in the London Neon project** — done (owner, 2026-11-26; staging ran fine after the US project went) (Branches → New branch,
      from the production branch) and point Railway **staging**'s `DATABASE_URL` at it.
- [x] **Done (owner, 2026-11-26) — Delete the old US Neon project** (both branches) once production has run cleanly
      on London for a week *and* staging has moved. Until then a copy of
      coach data remains in the US, which the privacy policy (§6) no longer allows for.
- [x] **`staging` branch exists on GitHub** (last used 2026-11-26 for the walkthrough; level
      with `main`). *Still worth a glance that Railway's staging environment builds from it.*
- [x] **Measure after the move** — done 2026-09-29: `Server-Timing` shows ~16ms per query
      (was ~260ms) with 0 new connections per request (pooling works; distance was the cause).

## Ease-of-use sprint (from the 2026-11-24 audit + owner review)

**Built locally 2026-11-24, frontend only (not pushed yet):** settings remembered per team (from the
team's latest match/tournament, so it works on any device), age groups under the size buttons
(U8–U9 / U10–U11 / U12–U13, no "FutureFit" wording), "N of M coming" on both player pickers,
"Keeper only" / "No DEF" badges + a warning in the player form, no skill stars on the tournament
picker, tap a live player → Goal / Injured (injured asks who comes on and keeps the rest of the
slot put), one LIVE marker, Next starts the next period once its clock has run, plan grid with
"Q1 start/mid" headers + first names + skill row behind a toggle, onboarding → add players,
"Save & add another", back/button labels.

**Built locally 2026-11-24, round 2 (backend → goes via staging):**
- ✅ **Login fix:** `pool_pre_ping` + `pool_recycle` on the Postgres engine (Neon drops idle
  connections → first request 500 → "Something went wrong"), plus one quiet retry on request-link.
- **CI fixed:** installs from `uv.lock` (was red since Sep on FastAPI 0.165).
- ✅ Login + CI fixes **SHIPPED** to staging + main 2026-11-24 (`dc5b116`, SW v62). The rest below is still local.
- **Rested vs unavailable:** unticking a player on the season picker offers Unavailable
  (default) / Rested. Rested is stored (`match_rested`, migration `b8e2f4a6c9d1`).
  `GET /api/matches/stats/owed` gives the advisory "N′ owed" per player, from finished Equal-play season
  matches. It shows on Season Stats ("Balance" column + player-history tile); moved off the picker and review screen 2026-12-04 (owner: felt naggy while planning). The engine is untouched. Tournaments don't have it (one-day event).
- **DEF not special:** migration `a3d7c1e9f4b2` clears `def_restricted`; "No DEF" badge removed.
- **Keeper only? asked explicitly** when only GK is ticked.
- **Housekeeping:** `render.yaml` / `Procfile` deleted; `feat/multi-user`, `feature/v0.4-ui`,
  `feature/v0.5-api` deleted locally + on GitHub. Manual left for the owner: shut down the Render
  services; Neon London staging branch + delete the US project (infra list above).

**Owner decisions (2026-11-24):** season fairness = advisory flag ✓ · keeper: no engine change ·
settings per team ✓ · keep 6v6 · stats in minutes · shirt numbers fine as-is · **never:** parent
view, 11v11, league cap warnings · MoM/assists low priority.

**Granular positions — built 2026-11-24, on `main` 2026-11-25 (SW v68).** "Detailed
positions" switch on the squad page (`squads.granular_positions`, migration `c4f1a8e2d7b3`); turning
it on asks first. Picks become GK · LB/CB/RB · LM/CM/CAM/RM · LW/CF/RW (CB2→CB, CM2→CM, CF2→CF).
**Reversible by design (owner wanted coaches to try it):** picks are stored as given and the toggle
only changes how they're read (`models.rotation.position_mode` / `picks_allow`). Off = a detailed
pick reads as its line; a band pick always covers its whole line, so squads half-converted still
plan sensibly. Each detailed position counts for rotation variety when on (LW ≠ RW). Also fixed
for both modes: a same-slot repair pass stops the greedy assigner stranding a narrow picker (e.g.
DEF-only at RM), and late swap passes (skill balance, mid-quarter alignment) can no longer move a
player out of a pick. Tournament chips stay by line but keep detailed picks. Tests:
`tests/unit/algorithm/test_granular_positions.py`, `tests/integration/test_granular_positions_api.py`,
`tests/e2e/test_granular_positions.py`.

## ▶ Next up (recommendation, updated 2026-11-26)

Tier 1 is done and T3.2 phases 1–2 are live, so the order below is by risk to live coaches
first, then value × effort. Details for each are in the tier sections further down.

1. ~~**Close the US Neon loose end**~~ — **done (owner, 2026-11-26).** Optional 1-min check: the Neon
   console lists only the London (`aws-eu-west-2`) project.
2. ~~Make `def_restricted` truly hard~~ — **dropped (owner, 2026-11-24).** The last-resort
   fallback is acceptable: the coach already sees an "out of position" warning, so it stays soft.
3. ~~League daily playing-time cap in tournaments~~ — **dropped (owner, 2026-11-24).**
4. **T2.1 Man of the Match + assists** — owner: low priority (2026-11-24).
5. ~~**T2.2 SEO cornerstone**~~ — on-site content built 2026-11-23 (4 guides + hub); sitemaps submitted to Google + Bing; remaining: outreach.
6. ~~**What's new + first-run walkthrough**~~ — **LIVE 2026-11-26.** Kept for reference:
   - **What's new — LIVE on `main` 2026-11-25 (`frontend/whats-new.js`, SW v72, 6 slides incl. multiple teams; `?whatsnew=reset` re-shows it).** Full-screen, skippable
     carousel: one slide per feature, each with a small looping animation, what it does, a
     plain-English **Why** (coach reasons only — never tech), and where to find it. Opens by
     default on the next visit for every set-up coach (assistants skip head-only slides); brand-new
     coaches never see it. Skip → toast "Check out what's new any time in ⚙ Settings" + the
     Settings button and its "✨ What's new" entry glow until viewed. To announce a batch: add
     slides at the top of `SLIDES` and bump `WHATS_NEW_VERSION`. Seen-state is per device
     (localStorage) — move to the account if coaches complain about seeing it twice.
   - **First-run walkthrough + first-use intros — LIVE on `main` 2026-11-26 (via `staging`, migration
     `d2a7f4c9e1b6`).** Plan: `docs/archive/WALKTHROUGH_PLAN.md`; copy from the owner-edited review doc.
     `frontend/intro.js` = the shared carousel (What's new now uses it too); `frontend/intros.js` =
     the cards + seen-state. 4-card welcome tour before the team-name screen; assistant welcome
     (3 cards) instead of What's new for new assistants; first-use intros for squad, new
     match/tournament, who's coming (rested), plan review, Tinker, live match, tournament lobby.
     Seen-state on `AccountDB.intros_seen` (migration `d2a7f4c9e1b6`), backfilled once in `/me` for
     existing coaches from their data. Settings: "Replay the welcome tour" + "Show tips on new
     screens". SW v74. Welcome card 2 copy ("FA guidance is to rotate positions, not pick by size") confirmed by owner 2026-11-26. Remaining: What's new seen-state is still per device (could move to
     `intros_seen` as `whats-new:<version>`).
7. ~~**Owner feedback batch**~~ — **LIVE on `main` 2026-11-26:**
   - Assistant-coaches animation: Coach / Assistant chips passing a mini formation (was a "Plan" box). SW v75.
   - **Make an assistant head coach** — `POST /api/teams/assistants/{id}/make-head` (`manage_team`).
     One head per team, so it's a swap: the old head stays on as an assistant and can then leave.
     Plans keep their creator. The new head gets an email. Settings → Assistant coaches → "Make head coach",
     behind a red "you'll no longer have full access" warning pop-up.
   - Settings "Help & FAQ" button shows **Coming soon** (disabled) until the page below is live.
   - Marketing nav/footers/breadcrumbs: "Guides" → **"Coaching notes"** (owner: "Guides" read like help). SEO titles keep "guides".
8. **Help section on the marketing site — ✅ LIVE (`e314223`).** *(owner, 2026-11-26)* Draft ready at `docs/drafts/help.html`
   (8-step getting started + 15 FAQs incl. "How come Level is free?", a "Keep Level free" tip/sponsor/feedback box, FAQPage JSON-LD; owner approved copy 2026-11-26; tip button → `ko-fi.com/keepthingslevel`). **Built locally 2026-11-26, awaiting owner test + push:** moved to `marketing/help.html`, Help in every top nav + footer (phone nav tightened ≤400px so it stays one row; footers wrap), grouped/carded FAQs + numbered steps + jump links, sitemap + llms.txt, app Settings button is now a link, SW v77) — kept OFF the site because pushes to `main`
   publish `marketing/`. To ship: owner reviews the copy → move to `marketing/help.html` → add "Help"
   to nav/footers, `sitemap.xml`, `llms.txt` → turn the app's Settings button into a link to
   `https://keepthingslevel.com/help` (`#settings-help-link`) and bump SW. Verify by content, not status
   code (Pages catch-all returns 200 for anything). Consider screenshots / short clips per step later.
9. Then **T3.2 P3** (comments + proposals) or **T3.1** per-quarter formation in tinker, depending on
   which a coach asks for first. Open question for the owner: should assistants be able to *run*
   (not edit) any match on matchday? Today only the plan owner or head coach can.
10. **Tinker in the plan (review) view — ✅ LIVE on `main` (SW v79+).** *Coach request.* A Tinker toggle on the single-match review **and** each
    tournament "Review all plans" card: tap a player cell to open the swap picker, tap two quarter
    headers to swap whole line-ups (both now behind the toggle). Local-only edits, live per-player
    totals that go red on the existing fair-share rule, shown in both flows. Swap picker also
    improved: "Replace <name>" + a "<quarter> · <position>" reminder, bench subs first (Signal-Lime
    accent), then on-pitch rearrange options ordered GK→DEF→MID→ATT. Frontend-only; e2e parity tests.
11. **Configurable rotations per period (slots per quarter/half) — ✅ LIVE on `main` 2026-12-04 (Beta; SW v83; owner tested on staging). Built on
    `feat/slots-per-period` → `staging` (owner request 2026-11-29). Do NOT merge to `main` on a
    Friday/Saturday — coaches play at weekends.**

    **Scope decisions (owner, 2026-12-04):**
    - **Hidden by default.** A team-level Settings switch **"Advanced slot management"**
      (`SquadDB.advanced_slots`, same pattern as `granular_positions`). Off = the setup form looks
      exactly as today and every match uses 2 slots/period + the preset sub limit.
    - **On** = the setup form shows two extra controls: **sub points per period (1–4)** and a
      **sub limit** (max changes at each mid-period sub point), defaulting to the team-size preset.
    - **Max 4 slots per period.** API validates `1 ≤ slots_per_period ≤ 4`.
    - Sub limit stored per match/tournament as a nullable override (`mid_period_subs`; null =
      preset), so existing matches keep the preset. It stays a **soft** cap (see Lessons).
    - Edit-length-on-finished-match is a separate follow-on, not in this build.

    **Build status (2026-12-04): shipped.** Owner ran the staging test plan (`docs/testplans/slots-per-period-staging.html`). Marked **Beta** (Settings switch, setup box, plan readout) and announced as the first What's new slide (`WHATS_NEW_VERSION` 2026-12).
    Engine + API + migration `b6e2c8f4a1d3` + setup-form controls + Settings → Match setup switch +
    plan grid/team-sheet/live-match generalised + e2e parity (`tests/e2e/test_slots_per_period.py`).
    Found along the way:
    - **Even-out-time pass** (`rotation_engine._even_out_time`): with 3–4 slots/period the greedy
      builder left ~20–100% of plans with a >1-slot gap; the pass (direct or two-step hand-overs,
      fair time over the soft sub cap) brings 1/3/4-slot plans to 0% over 200 seeds × 8 squads.
      **Now also runs on default 2-slot plans in equal-time mode (2026-12-04, measured).** Still
      skipped for 2-slot *competitive* plans — there it raised playing-time flags (5v5–7v7 ~55% → 63–72%),
      so those are unchanged vs before (verified identical over 30 seeds × all sizes/squads).
    - **9v9 gap — FIXED (2026-12-04, equal time):** 9v9 halves, 11–12 players (preferred keeper +
      can-play backup) had a 2-slot spread in 100% of plans. Enabling the pass for 2-slot equal plans
      cut >1-slot outfield gaps 9v9 64.7% → 2.1%, 7v7 30% → 3%, 6v6 40% → 3%, 5v5 26% → 3%; no
      longer bench runs; mid-period sub-limit excess (soft) 0 → 0.7% in 9v9. Regression test
      `test_9v9_equal_time.py`. Goes via staging (algorithm change).
    - **Short team fixed (production bug):** a period-start slot could field one player short in
      competitive mode (5 of 4,608 sampled default plans). Now topped up; regression test
      `test_full_team_every_slot.py`. The only change to default (2-slot) plans — verified by
      fingerprinting 4,608 plans against `main`.
    - **Bench-spell flag** now scales to one period off (`bench_streak_limit` = max(2, spp)) —
      identical at 2; without it every 3–4-slot plan flagged the resting keeper.
    - **Live clock "period time's up"** previously always assumed 10-min periods (the match
      envelope lacked `quarter_length_mins`); it now uses the real length (12.5-min 7v7 quarters,
      30-min halves). Matchday behaviour change — test on staging. Today every period is hard-split into exactly **2** slots (start + one mid-period
    sub); let the coach choose `slots_per_period` (1 = no mid-period sub, 2 = today's default, 3 = two
    sub points, …) and **show minutes per slot** (e.g. a 30-min half ÷ 3 = 10-min slots) on setup +
    the plan. Real coach feedback: wanted 10-min slots in a 30-min half.

    **Why this matters (real case, 2026-11-29):** a coach whose league plays **quarters** had no way
    to say "I sub once per quarter", so he set the match up as **2 Halves × 10 min** to force 4 slots —
    and every minutes figure in the stats came out wrong (the stored 20-min match didn't match his real
    game). Nothing was broken; the app just couldn't represent what he runs. This is the gap item 1 closes.

    **UX principle (owner, 2026-11-29): slots are their own choice, separate from quarters-vs-halves.**
    Two independent dimensions on the setup form:
    - **Period structure (quarters / halves)** — defines the natural breaks, period labels, the match
      clock, and the keeper-change points. Unchanged.
    - **How many slots/subs** — "how often do you rotate?", presented in a coach's words (e.g. *"Sub
      how many times per quarter?"* → 1 = only at the break, 2 = once mid-quarter, …), with a **live
      readout: "N slots total · M min each"** so a mis-set match (20-min total on a 40-min game) is
      obvious at a glance. Structurally this is still `slots_per_period` (slots must nest inside
      periods so the keeper + clock stay per-period), but it must *read* as a standalone sub-frequency
      control, not "advanced period maths".

    **Also raised (owner, 2026-11-29) — edit match length on a finished match.** A coach who mis-set
    the length wants to correct it *after* full time and have the stats re-derive, without redoing the
    match. Changing only `quarter_length_mins` on a completed match is safe (it doesn't change the slot
    structure, just minutes-per-slot in `analytics`). Smallest version: a narrow "edit match length"
    on the Full Time card (or via the existing reopen → edit → it's planned again). Decide during build;
    keep it to length-only on a completed match (changing slot count/periods would invalidate the
    recorded plan). Small follow-on to the finished-match work (item 12).

    **Locked decisions (owner, 2026-11-29):**
    - **Keeper changes only at period boundaries, never between slots within a period.** This is
      already the invariant ("GK never changes mid-period"); with N slots it means *one keeper per
      period, expanded across its N slots* — which actually simplifies the GK selector (no per-slot GK).
    - **Live timer = display only.** Show "each slot = X mins" on setup + the plan grid; the live
      match clock stays **per-period** as today (no `matchday.py`/server-clock changes). `analytics.py`
      slot→minutes becomes `period_length / slots_per_period` (today hard-codes `/2`).
    - **Sub-cap semantics (confirmed 2026-12-04):** `mid_period_subs` is a **per-transition**
      cap (each of the N−1 mid-period sub points allows up to that many changes) — smallest engine
      change, matches today's even→odd behaviour. (Alt: per-period budget = bigger rework; not chosen.)

    **The ripple (mapped 2026-11-29).** The "2 slots/period" assumption lives in *two* guises — total
    count (`periods * 2`) and period-parity (`slot_index % 2`: even=boundary, odd=mid). Both must become
    `slots_per_period`-aware. **Build BDD-first** (the slot-index features below encode the current maths —
    rewrite them to parametrize slots-per-period, watch them fail, then make them pass). Phased:
    - **1. Domain + config (unit-tested first).** `GameConfig.slots_per_period` field →
      `total_slots = periods * slots_per_period` (`models/game_config.py:88`); thread through every
      `GameConfig(...)` ctor, `PRESET_CONFIGS`, `build_tournament_config`, `season_config`, and
      `Match.half_quarters` (`models/match.py:29`). `SlotAssignment.quarter`/`is_first_half_of_quarter`
      (`models/rotation.py:150-157`) → `// slots_per_period` and `% slots_per_period == 0`.
    - **2. Engine.** `rotation_engine._build_slots` (`:443` `is_mid_period`), `_align_mid_quarter_positions`
      (`:350`, pairs `period*2/+1` → iterate all slots in each period group), `_mid_period_sub_excess`
      (`:537`), `validator` mid-period + sub-limit checks (`:259,275`), `skill_balancer` half-quarter
      pairing (`:195`). **GK selector** (`gk_selector.py`): every `//2`/`*2` and the per-quarter→2-slot
      expansion (`:154`) → expand each period's single GK across `slots_per_period` slots (per the locked
      keeper rule).
    - **3. DB + API.** Additive `MatchDB.slots_per_period` column + Alembic revision (default 2, so all
      existing matches are unchanged); add to create/response/update schemas (`matches.py`), `repositories.
      match_db_to_domain`, `match_service.build_match_config`, the `game-configs` endpoint, and
      **expose `slots_per_period` in the match response envelope** (`match_service.py:70-99`) — the
      frontend needs the number (today only `period_label` is sent).
    - **4. Frontend (two sources of truth kept in lockstep with the backend).** `pitch.js` `periodOf`/
      `livePeriod` (`:527`, `/2` → `/slotsPerPeriod`), `slotLabels`/`periodLabel` (`:92,502`, a/b → N
      suffixes or minute labels), the `% 2` sub-arrow/next-period/new-period-hint cues (`:739,977,1563`),
      and `plan-image.js` + `pitch.js` plan-grid `CHUNK=4` (derive from `slots_per_period`, group by
      periods). Add the **sub-frequency control** to `setup-form.js` — its own row, coach-worded ("Sub
      how many times per quarter?"), *separate* from the quarters/halves picker, with a live **"N slots
      total · M min each"** readout (also on the plan); thread the field through `season.js`'s payload.
    - **5. Tests to rewrite** (they hard-code 8/4/2): BDD `substitution_rules.feature`,
      `rotation_generation.feature`, `match_lifecycle.feature`; unit `test_game_config.py`,
      `test_match_service.py`, `test_validator_direct.py`, `test_fairness.py`, `test_soft_warnings.py`.
      Add a parametrized BDD scenario over `slots_per_period ∈ {1,2,3}`; add an e2e parity test
      (season+tournament) that generates with a non-2 value and checks the grid + minutes label.

    Season⇄tournament parity throughout. Goes via `staging` (engine + `backend/**` + migration).
12. **Finished-match review + un-finish (accidental end) — ✅ LIVE on `main` (SW v80+).** *"Coaches playing may accidentally start then end the match."* Shipped both parts:
    - **Player stats from the Full Time card.** New **"Player stats"** button opens a per-player
      table — slots, **minutes** and goals — in a modal (`GET /api/matches/{id}/stats` →
      `analytics.match_stats`, same aggregator as the tournament boards so numbers agree). *Not* the
      plan grid (owner 2026-11-29: the plan view + its pre-kick-off "Worth knowing" banner don't
      belong on a finished match — the coach wants stats).
    - **Reopen a finished match.** New `POST /api/matches/{id}/reopen` (`completed → planned`, keeps
      recorded goals, releases the clock, rejects non-completed; guarded via `controlled_match` so it
      reuses the plan-owner capability). Full Time card shows an editor-only **"Ended by mistake?
      Reopen match"** link behind a confirm → lands back on an editable plan that can be started again.
      Integration (`test_matches.py`) + e2e (`test_fulltime_reopen.py`, season+tournament parity).


13. **Late withdrawal + add back (minimal-change repair) — ✅ LIVE on `main` 2026-12-06 (SW v84, via staging).** *Coach
    request: "a plan tinkered the night before, a child calls in sick on the morning."* While
    tinkering a planned match: **Player unavailable** / **Add a player** (review screen, tournament
    cards, pitch). The server *repairs* rather than regenerates (`backend/algorithm/withdraw.py`):
    only the withdrawn child's spots are filled (bench player who's played least → sub limit → picks
    → continuity); keeper one per period, a real keeper first unless **Rotate keeper?** is on (then
    fair time first); equal-time plans get a few reported evening-out swaps. Add back: fills short
    spots, a real keeper reclaims goal, then takes spots from the most-played until the gap ≤ 1
    (cumulative across a tournament). Every change is previewed before saving (`preview: true`).
    Tournament: **Rest of the tournament / This match only** (`POST /api/tournaments/{id}/withdraw-player`,
    every not-started match; preview == saved). Routes: `POST /api/matches/{id}/withdraw-player`,
    `/add-back-player`, `GET /addable-players`. Planned matches only (live = Injured / Remove).
    What's new slide (`2026-12b`, replaced "Assistant coaches") + Help FAQ. Sweep of ~1.7k random
    plans: ~0.6 extra changes per withdrawal, never short / no mid-period keeper change.

## Backlog (unordered — ▶ Next up says what's next)

### Growth & content

**T2.1 Shareable match-day moments.** The share-image is the viral surface. Progress:
- **"Level" branding on the shared match report** — ✅ **DONE.** Wordmark/spirit-level mark on
  the share image so every WhatsApp post is a soft ad.
- **Share the team sheet (pre-match)** — ✅ **SHIPPED (built 2026-09-13, on `main`).** Came
  straight from watching a coach screenshot the plan grid and paste it into the co-coaches'
  WhatsApp group. `frontend/plan-image.js` renders that same grid as a branded PNG (positions ×
  periods with full names, a per-period BENCH row, the ⚡ skill-total row, slots-per-player totals, `keepthingslevel.com`
  footer) behind a **Share** button in the review-screen header. **Portrait by design** — the
  grid wraps after 4 periods and stacks (same split the review screen uses on mobile), so the
  image reads on a phone in a group chat rather than shrinking to a landscape strip — so it covers a season match, a
  single tournament match, and the tournament "Review all plans" page (every match stacked in one
  image). Native share sheet on mobile, download fallback on desktop. Both flows feed it through
  `state.reviewShare` / `setReviewShare()`, so season ⇄ tournament parity is structural. SW→v50;
  e2e `tests/e2e/test_share_plan.py` (parametrized season/tournament + the all-plans page).
- **Goal celebration** — ✅ **SHIPPED (built 2026-07-20, on `main`).** Firework-confetti burst
  (`celebrateGoal()` in `pitch.js`) on every goal-add path; `pointer-events:none` so it never
  blocks recording, self-removes, skipped under `prefers-reduced-motion`.
- **Man of the Match on the export** — ⏳ `motm_player_id` (nullable) on `MatchDB`; pick at
  full-time from players who actually played; render on the share image.
- **Record assists** — ⏳ per-player by id, on-pitch non-scorer, surfaced in stats + export.
- **Opposition own goals** — ✅ **SHIPPED 2026-11-14/16 (SW v59–v60).** Recorded live, credited
  to the team's score; a save that omits `own_goals` no longer wipes them.

**Cornwall Youth League 2026-27 rules — app-relevant clauses** (`docs/reference/cornwall-youth-league-rules-2026-27.pdf`,
added 2026-08-08). Not yet built against; the first two are candidate features.
- **Maximum playing time in one day**, by age group: U7 40min (60 in tournaments), U8/U9 40 (60),
  U10/U11 60 (90), U12/U13 80 (120), U14/U15 100 (150), U16 100 (150), U17/U18 120 (180).
  **Tournament mode has no notion of this** — cross-match fairness balances minutes between players
  but never caps a player's day. A coach can currently breach a league rule without being told.
- **Match-day squad ≤ double the team size** (Mini-Soccer). 5v5→10, 7v7→14, 9v9→18.
- **Subs, Mini-Soccer:** unlimited, at any stoppage, return subs allowed — so the engine's sub caps
  are a coaching preference here, not a league constraint. U11–U18: 5 from 5 return subs. 3v3: none.
- **Period lengths** are bounded per age group (e.g. U8/U9 quarters 5–10 min, U10/U11 10–12.5).
- **Formats the app does not support:** 3v3 (U7) and 11v11 (U12+ in this league). Worth knowing
  before demoing to a club with those age groups.

**T2.2 FA 2026/27 cornerstone blog + SEO content + reach.** 🟢 **On-site content BUILT (2026-11-23).**
`marketing/blog/` (Guides): cornerstone `fa-futurefit-2026-27-changes` + cluster posts
`youth-football-game-time-by-age`, `how-to-rotate-players-fairly`, `sharing-goalkeeper-time`, and
a `blog/index.html` hub. Each has Article + BreadcrumbList + FAQPage JSON-LD (FAQ mirrors the
visible "Quick answers"), sitemap + `llms.txt` entries, "Guides" in nav/footer site-wide, and
`why-equal-playing-time` now cites FutureFit. **Primary source: England Football, *FutureFit: Know
Your Format* (Feb 2026)** — formats by age (U7 3v3 · U8–9 5v5 · U10–11 7v7 · U12–13 9v9 · U14+
11v11), match lengths (6–10 / 40 / 50 / 60 / 70–90 min), laws table, and p.7: *"For u8 and above,
equal playing time (at least 50%) is the best practice recommendation."* Pages generated by a
one-off script (output committed as plain HTML; no build step). ✅ **Sitemap submitted to Google
Search Console (Domain property, verified via Cloudflare DNS) and Bing Webmaster Tools (2026-11-23).**
**Still to do (owner):** off-site outreach + County-FA listings below.
**Product implications spotted while researching FutureFit (not built):** (1) setup presets
could default match length/periods from the age group (5v5 = 40 min, 7v7 = 50, 9v9 = 60);
(2) the laws table lists a **power play** at U8–U11 — overlaps T3.1 "extra player / power
play"; (3) **6v6 is no longer an FA format**, and Level can't serve U7 3v3 (no rotation needed
— everyone plays) or **U14+ 11v11** coaches; 11v11 support is the bigger gap.
Original scope: Marketing-site blog
(`marketing/blog/`, plain HTML, `FAQPage`/`Article` JSON-LD, add to `sitemap.xml`).
Cornerstone + cluster posts on the FA 2026/27 youth changes, equal playing time, fair
rotation, game time by age, sharing keeper time. Off-site: creator outreach (cite/link
freely, **never imply endorsement without consent**), County-FA listings, community
participation, founder safeguarding credibility. *(SEO technical foundations ✅ shipped.)*


**T2.5 Weekly "Coaching notes" article (owner idea, 2026-11-26).** One new topical post a week on
`keepthingslevel.com/blog/` to build Google + AI-answer reputation (ChatGPT/Perplexity/Google AI
Overviews cite pages that answer a coach's question directly and cite sources).
- **Quality over cadence:** Google's helpful-content system demotes thin, samey posts. Each post must
  answer one real coach question, cite FA-owned sources where it makes a claim, and include something
  only the owner can add (a sideline story, a welfare-team view). If a week has nothing worth saying,
  skip it; fortnightly done well beats weekly done thin.
- **Workflow:** keep a topic backlog tied to the season calendar (pre-season squad planning, first
  match nerves, half-term tournaments, winter cancellations + owed time, parents on the touchline,
  end-of-season awards, FutureFit changes). Claude drafts from the post template (Article +
  FAQPage JSON-LD, sitemap + `llms.txt` entry, "Coaching notes" hub card); the owner adds the
  personal bit and approves; push to `main` publishes.
- **Measure:** Search Console impressions/clicks per post after 4–8 weeks; drop topics that never get impressions.
- Every post ends with a soft link to the app and the Help page, and gets shared in the communities below.

**T2.6 Community presence as Keep Things Level (owner idea, 2026-11-26).** Grassroots coach groups on
Facebook, Instagram and Reddit (e.g. r/bootroom), as the brand account, to bring in coaches.
- **Lead with help, not the link:** answer playing-time / rotation / tricky-parent questions; link a
  Coaching notes post when it genuinely answers the question; mention the app only when asked or when
  it is the answer, and always say "I built this". Most groups ban self-promotion, so read each
  group's rules and ask admins before posting about Level.
- **Instagram:** short clips of the share image, the plan grid and Tinker; one coaching tip per post
  that links back to a Coaching notes article.
- **Positive grassroots coaches** (owner suggestions: Coach Jonny / Football Fun Factory, Kev Weir):
  engage with and share their content, cite them in articles where relevant, and approach them about
  trying Level. **Never imply they endorse or use Level without their written OK** (same rule as the FA).
- **Track:** add "how did you hear about Level?" to the early-access form so we know which channel works.

### Bigger bets

**T3.1 Match-day engine features.**
- **Adjust formation in tinker mode, per-quarter.** *User's preferred approach (2026-07-20):*
  change the formation from within tinker mode, applying **only to the quarter being
  tinkered** — this reuses the existing tinker locked-slot model and
  `config.formation.outfield_positions()`, so it **eliminates the need to touch the rotation
  algorithm** (no mid-match re-derivation of future slots against a new global formation).
  Much smaller than the original "adjust formation mid-match" framing; could move earlier.
- **Add an extra player mid-match / power play** — per-slot size override so remaining slots
  recalc without corrupting fairness accounting. Trickiest item; pin with BDD first.

**T3.2 Assistant coach mode.** ✅ **P1, P1.5 and P2 SHIPPED to `main`/live (2026-11-14, SW v58)**; P3 planned — full plan + locked decisions in
**`docs/ASSISTANT_COACH_PLAN.md`**. `SquadMembershipDB` with per-team roles (one `head`, many
`assistant`s; an account can be head on its own team and assistant on another), with
capability-based guards in `deps.py` plus a deny-by-default route-coverage test.
- **P1 read-only:** assistants see stats, reports and plans (drafts included). Skill ratings are
  redacted server-side, while pooled slot totals stay visible. Assistant invites admit new people.
- **P1.5 assistant-authored plans — ✅ SHIPPED (2026-11-14, SW v58):** an
  assistant can create a match/tournament and edit, tinker and run the ones they own
  (`created_by_account_id` = plan owner, capability `author_plan`, per-row
  `editable_match`/`editable_tournament`); other assistants stay read-only; lists show "Plan by …".
  Also built: **head-coach hand-over** of a match/tournament to an assistant (and back), a
  **"Reviewed ✓" mark** (a mark, not an Accept gate; clears when the assistant changes the plan),
  **plan emails** both ways (opt-out in Settings), and assistants adding **temporary players**
  to tournaments they run.
- **P2 one controlling device + server clock — ✅ SHIPPED (2026-11-14):**
  Start Match claims control for that device; anyone else watches live (polled, read-only) and
  whoever may run the match can Take control; the clock lives on the server. Never enforced
  against a client that sends no device id, so a deploy can't strand a live match.
- **P3 comments + proposals (planned):** `PlanCommentDB`, `PlanProposalDB`. The head coach accepts, tinkers or rejects.
- Head-coach transfer deferred. Goes via `staging` (migrations/auth/deps).

**T3.4 Club view + funding (long term, owner 2026-11-26).** Today the owner covers running costs
personally; the Help page asks for Ko-fi tips and sponsors, plus coach feedback. Not a profit play,
just to cover costs and spread the word. The long-term route is clubs (or County FAs) paying so
their coaches use Level, and the thing a club would pay for is a **club view**.
- **Who:** a club role above teams: youth chairman, club welfare officer, (maybe) secretary or age-group
  coordinator. Head coaches still run their own teams.
- **What they see:** every team at the club and every player's playing time across the season. The
  welfare angle is the selling point: spot a child who's consistently getting little time, or a team
  that has drifted off equal time, before a parent complains. Read-only by default.
- **Price idea:** owner floated **£100 one-off per club**. Worth considering a yearly fee
  (~£100 a season) instead, because hosting is a yearly cost and clubs budget by season; a one-off
  doesn't cover year two. Decide before the first club conversation.
- **Build:** `ClubDB` + `ClubMembershipDB` (role `club_admin` | `welfare`), `SquadDB.club_id`;
  club-level capabilities in `deps.py` (the route-coverage test extends naturally); a club dashboard
  (teams list, cross-team playing-time table, flags); bulk invites for the club's coaches; a simple
  billing route (Stripe payment link / invoice to start, no in-app billing).
- **Before building — open questions:** do club officers see **skill ratings** (assistants don't)?
  Data protection: the club becomes a controller for its players' data, so the privacy policy and a
  short club agreement need updating. Does a coach have to agree to join the club, or can a club
  claim a team? Goes via `staging` (migrations, auth, deps).
- Public copy must never imply FA endorsement before there is one.

**T3.3 Export revisit.** An `.xlsx` export already exists (season: `GET /api/matches/export/season.xlsx`,
plus tournament stats export buttons — `services/spreadsheet_export.py`). Remaining: revisit it against
the review-screen data (per-slot plan grid).
*(Tinker undo/redo — formerly here — is **deprioritised altogether** and dropped from the roadmap.)*


## Decision points (only when the trigger fires)
- Open self-serve signup (drop the invite gate) — only after magic link + rate limiting proven.
- 8-a-side preset; knockout bracket structure.
- Local-first/offline sync and any monetization — re-evaluate only if real usage shows
  offline failures or hosting costs bite. Not before.


---

## Live risks

| Risk | Mitigation |
|---|---|
| A migration corrupts existing coaches' data | Additive Alembic revisions only; test backfills against a copy of prod-shaped data; migrations go via `staging` (`docs/STAGING.md`) |
| Two devices fight over a live match | One controlling device (`controlled_match`, 409 `not_controller`), never enforced against a request with no `X-Device-Id`, so a deploy can't strand a live match |
| Coach data outside the UK/EU | Old US Neon project still exists — delete it (infra list) |
| State leaks across teams on switch | Clear squad-scoped `state` + refetch on switch (both season and tournament); isolation tests assert A never reads B's active squad |
| Magic-link email deliverability (spam folders) | Resend with verified domain; invite flow doubles as fallback login |
| Cloudflare serves stale JS/sw.js for ~4h after deploy | Purge CF cache on deploy — incognito won't help (it's the CDN) |
